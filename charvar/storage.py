"""SQLite 存储：主体档案 + 生成记录 + ComfyUI 提交记录。

- 主体档案：全量 JSON 存储，schema 由 pydantic 校验，升级时兼容；
- runs.run_json：完整 GenerateResult，直接可回放/导出；
- comfy_prompts：ComfyUI /prompt 返回的 prompt_id，供后续关联图片与 caption。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from charvar import paths
from charvar.models import GenerateResult, SubjectProfile

_SCHEMA = """
CREATE TABLE IF NOT EXISTS subjects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    subject_id TEXT NOT NULL,
    preset TEXT NOT NULL,
    seed INTEGER NOT NULL,
    item_count INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    result_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_runs_subject ON runs(subject_id, created_at);
CREATE TABLE IF NOT EXISTS comfy_prompts (
    run_id TEXT NOT NULL,
    item_index INTEGER NOT NULL,
    variant_id TEXT NOT NULL,
    prompt_id TEXT NOT NULL,
    filename_prefix TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    output_files TEXT,
    PRIMARY KEY (run_id, item_index)
);
CREATE TABLE IF NOT EXISTS run_queue_settings (
    run_id TEXT PRIMARY KEY,
    params_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS openrouter_images (
    run_id TEXT NOT NULL,
    item_index INTEGER NOT NULL,
    variant_id TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'done',
    cost REAL,
    generation_id TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, item_index)
);
CREATE TABLE IF NOT EXISTS subject_images (
    subject_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'empty',
    source TEXT,
    provider TEXT,
    prompt TEXT NOT NULL DEFAULT '',
    file_path TEXT,
    prompt_id TEXT,
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (subject_id, kind)
);
CREATE TABLE IF NOT EXISTS subject_templates (
    subject_id TEXT PRIMARY KEY,
    template_md TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pose_images (
    -- 站点 id 去视角后缀（如 full_sexy_P001）；(source, pose_id, angle) 唯一
    -- —— depth 库（pose-db-02）与线稿库同 pose 集、同 id，主键必须带 source。
    source TEXT NOT NULL DEFAULT '',
    pose_id TEXT NOT NULL,
    angle TEXT NOT NULL,
    line TEXT NOT NULL DEFAULT '',
    number TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    -- data/ 相对路径（与 subject_images.file_path 同约定）
    file_path TEXT NOT NULL DEFAULT '',
    thumb_path TEXT NOT NULL DEFAULT '',
    display_type TEXT NOT NULL DEFAULT 'line',   -- line=人偶线稿 / depth=深度图（新值须配参考图分句）
    -- 该动作默认画幅（空 = 不指定；自建文本库用——生成时自动带出）
    aspect_ratio TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (source, pose_id, angle)
);
CREATE INDEX IF NOT EXISTS idx_pose_images_line ON pose_images(line, category);
CREATE TABLE IF NOT EXISTS pose_actions (
    -- 用户内容：每「库×动作×视角」一条的动作描述提示词（动作库页面展示/复制/
    -- 编辑用；source 区分 manual / ai_draft，与 source_id 是两码事）。独立于
    -- pose_images（可整批重灌的站点索引，用户文案不进它）。
    source_id TEXT NOT NULL DEFAULT '',
    pose_id TEXT NOT NULL,
    angle TEXT NOT NULL,
    action_text TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source_id, pose_id, angle)
);
CREATE TABLE IF NOT EXISTS pose_favorites (
    -- 收藏态（用户层，同 costume_favorites / pose_actions 哲学）：pose_images 重灌绝不碰。
    -- source_id 沿 pose_images.source 取值（pose-db-01/…）；自建库 = 新 source 值，键位直接沿用。
    source_id TEXT NOT NULL,
    pose_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (source_id, pose_id)
);
CREATE TABLE IF NOT EXISTS face_items (
    -- 人脸库索引层（可整批重灌，同 pose_images 哲学）：AI 架构虚构人物参考图。
    -- display_type 语义存条目级 = section：face=正面向き（只锚脸）/ styling=整体
    -- 造型（脸+发型+服装）；新值须配 LLM 锚定分句（import 按枚举把守）。
    source TEXT NOT NULL DEFAULT '',
    face_id TEXT NOT NULL,
    section TEXT NOT NULL DEFAULT 'face',
    hair TEXT NOT NULL DEFAULT '',                -- 发型类别（站点日文原文：ショート…）
    style TEXT NOT NULL DEFAULT '',               -- 日文发型细注（站点原文，多数空）
    width INTEGER NOT NULL DEFAULT 0,
    height INTEGER NOT NULL DEFAULT 0,
    bytes INTEGER NOT NULL DEFAULT 0,             -- 原寸 PNG 体积（来源数据）
    -- data/faces/<source>/ 相对路径（与 pose_images.file_path 同约定）
    file_path TEXT NOT NULL DEFAULT '',
    thumb_path TEXT NOT NULL DEFAULT '',
    sort_seq INTEGER NOT NULL DEFAULT 0,          -- 站点 catalog 数组次序（保持站点分组展示）
    media_type TEXT NOT NULL DEFAULT '',          -- real=真人/实拍感 / anime=动漫 / 空=未标（import 按登记表填）
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source, face_id)
);
CREATE INDEX IF NOT EXISTS idx_face_items_section ON face_items(source, section);
CREATE TABLE IF NOT EXISTS face_favorites (
    -- 收藏态（用户层，同 pose_favorites / costume_favorites 哲学）：face_items 重灌绝不碰。
    -- source_id 沿 face_items.source 取值；自建库 = 新 source 值，键位直接沿用。
    source_id TEXT NOT NULL,
    face_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (source_id, face_id)
);
CREATE TABLE IF NOT EXISTS knowledge_items (
    -- 知识库词条：外部内容（X/GitHub/网页）或手动笔记。
    -- raw = 来源原文逐字（存档层，永不程序性改写）；content = 整理后的可用笔记
    -- （LLM 起草或手写，可随时编辑）。source_type: x / github / web / manual。
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '',                -- 逗号分隔（SQLite LIKE 过滤即够，不建向量）
    source_type TEXT NOT NULL DEFAULT 'manual',
    source_url TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    raw TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',             -- 空 = 未整理
    content_source TEXT NOT NULL DEFAULT '',      -- ai / manual / 空 = 未整理
    captured_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_knowledge_tags ON knowledge_items(tags);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS costume_items (
    -- 可重灌索引层：站点快照（costume-db-01）与自建条目（studio）通用；
    -- 用户文本（prompt_text）不进这层 —— 在 costume_prompts（同 pose 双表分层）。
    source_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    display_type TEXT NOT NULL DEFAULT 'ghost',   -- ghost / flat_lay / …新值须配提示词句
    category TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL DEFAULT '',               -- 中文展示名（站点条目缺省 = item_id 语义）
    keywords TEXT NOT NULL DEFAULT '',            -- 「服装要点」注记的原料
    file_path TEXT NOT NULL DEFAULT '',           -- 参考图原寸（png；data/ 相对路径；空 = 纯文本服装）
    image_path TEXT NOT NULL DEFAULT '',          -- 详情图（img/webp）
    thumb_path TEXT NOT NULL DEFAULT '',          -- 缩略图（thumbs/webp）
    subject_policy TEXT NOT NULL DEFAULT '',      -- json：clothing/accessories 策略（为空 = 无策略）
    caption_tags TEXT NOT NULL DEFAULT '',        -- json：贴字 caption token 映射（为空 = 缺省 id）
    sort_order INTEGER NOT NULL DEFAULT 0,        -- 家族内次序（outfit 组合变体 = reel 播放次序）
    media_type TEXT NOT NULL DEFAULT '',          -- real=真人/实拍感 / anime=动漫 / 空=未标（import 按登记表填）
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source_id, item_id)
);
CREATE TABLE IF NOT EXISTS costume_prompts (
    -- 用户文本层（类 pose_actions）：每条服装的文生图提示词；catalog 重灌绝不碰。
    source_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    prompt_text TEXT NOT NULL DEFAULT '',         -- 服装段（wearing 语义，进批的服装文本）
    ref_prompt TEXT NOT NULL DEFAULT '',          -- 平铺制图提示词（参考图重生成用；空 = 没写过）
    source TEXT NOT NULL DEFAULT 'manual',        -- manual / ai_draft
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (source_id, item_id)
);
CREATE TABLE IF NOT EXISTS costume_favorites (
    -- 收藏态（用户层，同 pose 双表分层哲学）：catalog 重灌绝不碰。
    source_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (source_id, item_id)
);
CREATE TABLE IF NOT EXISTS adhoc_favorites (
    -- 图片页「最近生成」收藏（用户层，同三库收藏哲学）：独立于 manifest / 目录扫描；
    -- 不写 manifest（改 manifest 会触发列表缓存重读，也容易和轮询写盘打架）。
    run_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);
"""

# 已存在的旧库补列（SQLite 无静默 ALTER，逐一尝试即可）
_MIGRATIONS = """
ALTER TABLE comfy_prompts ADD COLUMN output_files TEXT;
ALTER TABLE subject_images ADD COLUMN provider TEXT;
ALTER TABLE costume_items ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0;
ALTER TABLE costume_prompts ADD COLUMN ref_prompt TEXT NOT NULL DEFAULT '';
ALTER TABLE costume_items ADD COLUMN media_type TEXT NOT NULL DEFAULT '';
ALTER TABLE face_items ADD COLUMN media_type TEXT NOT NULL DEFAULT '';
ALTER TABLE pose_images ADD COLUMN aspect_ratio TEXT NOT NULL DEFAULT '';
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _rebuild_pose_images_pk(conn: sqlite3.Connection) -> None:
    """pose_images 主键 (pose_id, angle) 迁到 (source, pose_id, angle)；补 display_type 列。

    CREATE TABLE IF NOT EXISTS 撑不出主键变更 —— 检测到旧形状时整表重建。
    索引层可整批重灌，迁移不走丢数据兜：存量行按当时的事实回填
    （source 都补 pose-db-01，display_type 补 line），文件路径原样带回。
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(pose_images)")}
    if not columns or "display_type" in columns:
        return  # 全新库（建表即新形状）或已迁移
    conn.executescript(
        """
        CREATE TABLE pose_images_new (
            source TEXT NOT NULL DEFAULT '',
            pose_id TEXT NOT NULL,
            angle TEXT NOT NULL,
            line TEXT NOT NULL DEFAULT '',
            number TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            category TEXT NOT NULL DEFAULT '',
            file_path TEXT NOT NULL DEFAULT '',
            thumb_path TEXT NOT NULL DEFAULT '',
            display_type TEXT NOT NULL DEFAULT 'line',
            aspect_ratio TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (source, pose_id, angle)
        );
        INSERT INTO pose_images_new
            (source, pose_id, angle, line, number, title, category, file_path, thumb_path, display_type)
            SELECT CASE WHEN source IS NULL OR source = '' THEN 'pose-db-01' ELSE source END,
                   pose_id, angle, line, number, title, category,
                   file_path, thumb_path, 'line'
            FROM pose_images;
        DROP TABLE pose_images;
        ALTER TABLE pose_images_new RENAME TO pose_images;
        CREATE INDEX IF NOT EXISTS idx_pose_images_line ON pose_images(line, category);
        """
    )
    conn.commit()


def _rebuild_pose_actions_pk(conn: sqlite3.Connection) -> None:
    """旧 pose_actions 逐代迁到 (source_id, pose_id, angle)。

    CREATE TABLE IF NOT EXISTS 撑不出主键变更 —— 检测到旧形状时整表重建：
    v1 表没有 angle → 存量动作级描述迁到「正面」（不回退：描述里的画面事实
    按正面理解）；v2 表有 angle 没有 source_id → 库 id 统一补 pose-db-01
    （当时的唯一库）。source（manual/ai_draft）永远原样带回。
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(pose_actions)")}
    if not columns or ("angle" in columns and "source_id" in columns):
        return  # 全新库（建表即新形状）或已迁移
    angle_expr = "angle" if "angle" in columns else "'正面'"
    conn.executescript(
        """
        CREATE TABLE pose_actions_new (
            source_id TEXT NOT NULL DEFAULT '',
            pose_id TEXT NOT NULL,
            angle TEXT NOT NULL,
            action_text TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'manual',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (source_id, pose_id, angle)
        );
        INSERT INTO pose_actions_new (source_id, pose_id, angle, action_text, source, created_at, updated_at)
            SELECT 'pose-db-01', pose_id, """ + angle_expr + """,
                   action_text, source, created_at, updated_at
            FROM pose_actions;
        DROP TABLE pose_actions;
        ALTER TABLE pose_actions_new RENAME TO pose_actions;
        """
    )
    conn.commit()


def _backfill_media_types(conn: sqlite3.Connection) -> None:
    """把 media_type 引入前列引入为空的存量行按登记表 default 回填（幂等）。

    登记表是各服务的常量（costumes.COSTUME_SOURCES / faces.FACE_SOURCES 的
    `media` 键），延迟导入防环；import 重灌也会填列，这里只救「不再重灌」的
    存量库。'' 意为未标，回填只动空值行、不动用户将来手工改过的值。
    """
    from charvar.costumes import COSTUME_SOURCES
    from charvar.faces import FACE_SOURCES

    # 两表 source 列名不同：costume_items=source_id，face_items=source
    for table, source_col, registry in (
        ("costume_items", "source_id", COSTUME_SOURCES),
        ("face_items", "source", FACE_SOURCES),
    ):
        for source_id, definition in registry.items():
            media = str(definition.get("media") or "")
            if not media:
                continue
            conn.execute(
                f"UPDATE {table} SET media_type = ? WHERE {source_col} = ? AND media_type = ''",
                (media, source_id),
            )
    conn.commit()


def connect(db_path: Path | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else paths.db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    cur_columns = {row[1] for row in conn.execute("PRAGMA table_info(comfy_prompts)")}
    for statement in filter(None, (s.strip() for s in _MIGRATIONS.split(";"))):
        if "output_files" in statement and "output_files" in cur_columns:
            continue
        try:
            conn.execute(statement)
        except sqlite3.OperationalError:
            pass  # 列已存在等幂等迁移
    _rebuild_pose_images_pk(conn)
    _rebuild_pose_actions_pk(conn)
    try:
        _backfill_media_types(conn)
    except sqlite3.OperationalError:
        pass  # 表还没建齐等极端态不拦启动
    return conn


# ---------- 主体档案 ----------

def save_subject(conn: sqlite3.Connection, profile: SubjectProfile, *, replace: bool = True) -> None:
    """replace=True 时 upsert（PUT）；False 时仅新建，同 id 会抛 sqlite3.IntegrityError（POST）。"""
    now = utcnow()
    values = (profile.id, profile.name, profile.model_dump_json(), now, now)
    if replace:
        conn.execute(
            """INSERT INTO subjects (id, name, profile_json, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET
                 name=excluded.name, profile_json=excluded.profile_json, updated_at=excluded.updated_at""",
            values,
        )
    else:
        conn.execute(
            "INSERT INTO subjects (id, name, profile_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            values,
        )
    conn.commit()


def get_subject(conn: sqlite3.Connection, subject_id: str) -> SubjectProfile | None:
    row = conn.execute("SELECT profile_json FROM subjects WHERE id = ?", (subject_id,)).fetchone()
    if row is None:
        return None
    return SubjectProfile.model_validate_json(row["profile_json"])


def list_subjects(conn: sqlite3.Connection) -> list[SubjectProfile]:
    rows = conn.execute("SELECT profile_json FROM subjects ORDER BY id").fetchall()
    return [SubjectProfile.model_validate_json(row["profile_json"]) for row in rows]


def delete_subject(conn: sqlite3.Connection, subject_id: str) -> bool:
    cur = conn.execute("DELETE FROM subjects WHERE id = ?", (subject_id,))
    conn.commit()
    return cur.rowcount > 0


# ---------- 生成记录 ----------

def save_run(conn: sqlite3.Connection, result: GenerateResult) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO runs
           (run_id, subject_id, preset, seed, item_count, created_at, result_json)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (
            result.run_id,
            result.subject_id,
            result.preset,
            result.seed,
            len(result.items),
            utcnow(),
            result.model_dump_json(),
        ),
    )
    conn.commit()


def get_run(conn: sqlite3.Connection, run_id: str) -> GenerateResult | None:
    row = conn.execute("SELECT result_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        return None
    return GenerateResult.model_validate_json(row["result_json"])


def list_runs(conn: sqlite3.Connection, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        """SELECT run_id, subject_id, preset, seed, item_count, created_at,
                 (SELECT COUNT(*) FROM comfy_prompts cp WHERE cp.run_id = runs.run_id) AS comfy_count
          FROM runs ORDER BY created_at DESC, run_id DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    return [dict(row) for row in rows]


def delete_run(conn: sqlite3.Connection, run_id: str) -> bool:
    cur = conn.execute("DELETE FROM runs WHERE run_id = ?", (run_id,))
    conn.execute("DELETE FROM comfy_prompts WHERE run_id = ?", (run_id,))
    conn.execute("DELETE FROM openrouter_images WHERE run_id = ?", (run_id,))
    conn.execute("DELETE FROM run_queue_settings WHERE run_id = ?", (run_id,))
    conn.commit()
    return cur.rowcount > 0


# ---------- ComfyUI 提交记录 ----------

def save_comfy_submission(
    conn: sqlite3.Connection,
    run_id: str,
    item_index: int,
    variant_id: str,
    prompt_id: str,
    filename_prefix: str,
    output_files: list[dict[str, str]] | None = None,
) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO comfy_prompts
           (run_id, item_index, variant_id, prompt_id, filename_prefix, submitted_at, output_files)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (run_id, item_index, variant_id, prompt_id, filename_prefix, utcnow(), json.dumps(output_files or [], ensure_ascii=False)),
    )


def save_comfy_submissions(conn: sqlite3.Connection, run_id: str, submissions: list[dict[str, Any]]) -> None:
    for entry in submissions:
        prompt_id = entry.get("prompt_id")
        if not entry.get("ok") or not prompt_id:
            continue
        save_comfy_submission(
            conn,
            run_id,
            int(entry["index"]),
            str(entry["variant_id"]),
            str(prompt_id),
            str(entry["filename_prefix"]),
            entry.get("files") or [],
        )
    conn.commit()


def list_comfy_submissions(conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT item_index, variant_id, prompt_id, filename_prefix, submitted_at, output_files FROM comfy_prompts WHERE run_id = ? ORDER BY item_index",
        (run_id,),
    ).fetchall()
    result = []
    for row in rows:
        data = dict(row)
        data["output_files"] = json.loads(data["output_files"]) if data["output_files"] else []
        result.append(data)
    return result


# ---------- OpenRouter 生图记录 ----------

def save_openrouter_image(
    conn: sqlite3.Connection,
    run_id: str,
    item_index: int,
    variant_id: str,
    *,
    model: str = "",
    status: str = "done",
    cost: float | None = None,
    generation_id: str = "",
    error: str = "",
) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO openrouter_images
           (run_id, item_index, variant_id, model, status, cost, generation_id, error, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (run_id, item_index, variant_id, model, status, cost, generation_id, error, utcnow()),
    )


def save_openrouter_images(conn: sqlite3.Connection, run_id: str, entries: list[dict[str, Any]]) -> None:
    for entry in entries:
        # status 优先取 entry 自带的；没带就从 ok 推导 —— 失败条目绝不能落成 "done"
        status = str(entry.get("status") or ("done" if entry.get("ok") else "error"))
        save_openrouter_image(
            conn,
            run_id,
            int(entry["index"]),
            str(entry["variant_id"]),
            model=str(entry.get("model") or ""),
            status=status,
            cost=entry.get("cost"),
            generation_id=str(entry.get("generation_id") or ""),
            error=str(entry.get("error") or ""),
        )
    conn.commit()


def list_openrouter_images(conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT item_index, variant_id, model, status, cost, generation_id, error, created_at "
        "FROM openrouter_images WHERE run_id = ? ORDER BY item_index",
        (run_id,),
    ).fetchall()
    return [dict(row) for row in rows]


# ---------- 入队参数快照（重新生成时原样重放） ----------
def save_queue_settings(conn: sqlite3.Connection, run_id: str, params: dict[str, Any]) -> None:
    """批量入队时快照最终生效参数（请求级值，重放时再走同一预检路径）；单条重新提交不必更新。"""
    conn.execute(
        """INSERT OR REPLACE INTO run_queue_settings (run_id, params_json, updated_at)
           VALUES (?, ?, ?)""",
        (run_id, json.dumps(params, ensure_ascii=False), utcnow()),
    )
    conn.commit()


def get_queue_settings(conn: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT params_json FROM run_queue_settings WHERE run_id = ?", (run_id,)
    ).fetchone()
    if row is None:
        return None
    return json.loads(row["params_json"])


# ---------- 主体档案图片 ----------

def get_subject_image(conn: sqlite3.Connection, subject_id: str, kind: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM subject_images WHERE subject_id = ? AND kind = ?",
        (subject_id, kind),
    ).fetchone()
    return dict(row) if row is not None else None


def upsert_subject_image(conn: sqlite3.Connection, entry: dict[str, Any]) -> None:
    """全量 upsert 一行主体图片记录（entry 需含 subject_id/kind 及各字段）。"""
    now = utcnow()
    conn.execute(
        """INSERT INTO subject_images
           (subject_id, kind, status, source, provider, prompt, file_path, prompt_id, error, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(subject_id, kind) DO UPDATE SET
             status=excluded.status, source=excluded.source, provider=excluded.provider,
             prompt=excluded.prompt,
             file_path=excluded.file_path, prompt_id=excluded.prompt_id, error=excluded.error,
             updated_at=excluded.updated_at""",
        (
            entry["subject_id"],
            entry["kind"],
            entry.get("status", "empty"),
            entry.get("source"),
            entry.get("provider"),
            entry.get("prompt", ""),
            entry.get("file_path"),
            entry.get("prompt_id"),
            entry.get("error", ""),
            entry.get("created_at") or now,
            now,
        ),
    )
    conn.commit()


def list_subject_images(conn: sqlite3.Connection, subject_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM subject_images WHERE subject_id = ? ORDER BY kind",
        (subject_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def delete_subject_image(conn: sqlite3.Connection, subject_id: str, kind: str) -> bool:
    cur = conn.execute(
        "DELETE FROM subject_images WHERE subject_id = ? AND kind = ?",
        (subject_id, kind),
    )
    conn.commit()
    return cur.rowcount > 0


def delete_subject_images(conn: sqlite3.Connection, subject_id: str) -> None:
    conn.execute("DELETE FROM subject_images WHERE subject_id = ?", (subject_id,))
    conn.commit()


# ---------- 主体通用模板 ----------

def get_subject_template(conn: sqlite3.Connection, subject_id: str) -> str | None:
    row = conn.execute(
        "SELECT template_md FROM subject_templates WHERE subject_id = ?",
        (subject_id,),
    ).fetchone()
    return row["template_md"] if row is not None else None


def save_subject_template(conn: sqlite3.Connection, subject_id: str, template_md: str) -> None:
    conn.execute(
        """INSERT INTO subject_templates (subject_id, template_md, updated_at)
           VALUES (?, ?, ?)
           ON CONFLICT(subject_id) DO UPDATE SET
             template_md=excluded.template_md, updated_at=excluded.updated_at""",
        (subject_id, template_md, utcnow()),
    )
    conn.commit()


def delete_subject_template(conn: sqlite3.Connection, subject_id: str) -> None:
    conn.execute("DELETE FROM subject_templates WHERE subject_id = ?", (subject_id,))
    conn.commit()


# ---------- 设置 ----------

def get_setting(conn: sqlite3.Connection, key: str) -> Any | None:
    row = conn.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return None
    try:
        return json.loads(row["value_json"])
    except json.JSONDecodeError:
        return None


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        """INSERT INTO settings (key, value_json, updated_at)
           VALUES (?, ?, ?)
           ON CONFLICT(key) DO UPDATE SET
             value_json=excluded.value_json, updated_at=excluded.updated_at""",
        (key, json.dumps(value, ensure_ascii=False), utcnow()),
    )
    conn.commit()


def list_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute("SELECT key, value_json FROM settings").fetchall()
    out: dict[str, Any] = {}
    for row in rows:
        try:
            out[row["key"]] = json.loads(row["value_json"])
        except json.JSONDecodeError:
            continue
    return out
