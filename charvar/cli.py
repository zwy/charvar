"""Typer CLI（设计文档 §7.1）。

常用命令：
  charvar subject add presets/subjects/silver_witch.yaml
  charvar subject prompt front --material "..." --out front_prompt.txt
  charvar presets list
  charvar gen --subject silver_witch --preset q21_default_30 --seed 42 --out ./out
  charvar gen ... --format comfyui --workflow <workflows目录名称或路径> [--wait]
  charvar image comfyui --prompt "..." --ref ref.png --out out.png
  charvar image openrouter --prompt "..." --out out.png
  charvar image dreamina --prompt "..." --out out.png
  charvar serve --port 8710
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Optional

import typer
import yaml

from charvar import paths, storage
from charvar.exporters import captions as captions_exporter
from charvar.exporters import comfyui as comfyui_exporter
from charvar.exporters import jsonl as jsonl_exporter
from charvar.exporters import txt as txt_exporter
from charvar.models import GenerateRequest, SubjectProfile
from charvar.preset_loader import PresetError, list_presets, load, load_file
from charvar import outfit as outfit_service
from charvar import hairstyle as hairstyle_service
from charvar import overlay as overlay_service

app = typer.Typer(
    help="角色变体提示词生成器：主体档案 + 预设维度 + 种子稳定的背景/光照 → ComfyUI 提示词",
    no_args_is_help=True,
)
subject_app = typer.Typer(help="主体档案（SQLite 存储）", no_args_is_help=True)
subject_image_app = typer.Typer(help="主体档案图片（槽位图导入）", no_args_is_help=True)
presets_app = typer.Typer(help="YAML 预设", no_args_is_help=True)
image_app = typer.Typer(help="图片：给一段提示词直接出一张图", no_args_is_help=True)
video_app = typer.Typer(help="视频：给一段提示词直接出一段视频（OpenRouter / 即梦，异步作业）", no_args_is_help=True)
tts_app = typer.Typer(help="语音：给一段文本直接出一段语音（OpenRouter，同步）", no_args_is_help=True)
app.add_typer(subject_app, name="subject")
subject_app.add_typer(subject_image_app, name="image")
app.add_typer(presets_app, name="presets")
recipes_app = typer.Typer(help="视频配方：线性步骤执行器（出图批 → 贴字 → 本地合成）", no_args_is_help=True)
app.add_typer(recipes_app, name="recipes")
app.add_typer(image_app, name="image")
app.add_typer(video_app, name="video")
upscale_app = typer.Typer(help="放大：视频短边 / 图片长边放大到目标档位（SeedVR2 / FFmpeg）", no_args_is_help=True)
app.add_typer(upscale_app, name="upscale")
app.add_typer(tts_app, name="tts")
music_app = typer.Typer(help="音乐：给一段提示词直接出一行歌曲（OpenRouter Lyria，同步流式）", no_args_is_help=True)
app.add_typer(music_app, name="music")
gif_app = typer.Typer(help="GIF：给一段提示词直接出一张动画图（OpenRouter gpt-image-2.6，同步）", no_args_is_help=True)
app.add_typer(gif_app, name="gif")
pose_app = typer.Typer(help="姿势库（pose-db-01 人偶线稿参考图）", no_args_is_help=True)
app.add_typer(pose_app, name="pose")
costume_app = typer.Typer(help="服饰库（costume-db-01 服饰参考图）", no_args_is_help=True)
app.add_typer(costume_app, name="costume")
face_app = typer.Typer(help="人脸库（face-db-01 AI 架构虚构人物参考图）", no_args_is_help=True)
app.add_typer(face_app, name="face")
knowledge_app = typer.Typer(help="知识库：外部内容/笔记存档 + LLM 整理（X / GitHub / 手动）", no_args_is_help=True)
app.add_typer(knowledge_app, name="knowledge")
prompt_app = typer.Typer(help="提示词加工：按标准改写（多条标准可同时应用）", no_args_is_help=True)
app.add_typer(prompt_app, name="prompt")


def _die(message: str) -> None:
    typer.secho(f"错误：{message}", fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


def _profile_from_file(path: Path) -> SubjectProfile:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        _die(f"无法读取主体档案 {path}：{exc}")
    try:
        return SubjectProfile.model_validate(data)
    except Exception as exc:  # noqa: BLE001 - 转成友好提示
        _die(f"主体档案 {path} 校验失败：{exc}")


def _resolve_subject(value: str) -> SubjectProfile:
    path = Path(value)
    if path.exists() and path.suffix in (".yaml", ".yml", ".json"):
        profile = _profile_from_file(path)
        return profile
    with storage.connect() as conn:
        subject = storage.get_subject(conn, value)
    if subject is None:
        _die(f"主体档案不存在：{value}（先 charvar subject add <file.yaml>，或直接给 YAML 路径）")
    return subject


# 模板入库的体积上限，与 API 的 PUT /subjects/<id>/template 同口径（字节）
_TEMPLATE_MAX_BYTES = 200_000

# derive 写在 yaml 头的模板溯源指纹：sha256:<hex>
_FINGERPRINT_RE = re.compile(r"sha256:([0-9a-f]{12,64})")


def _template_fingerprint(yaml_path: Path) -> str | None:
    """读 yaml 头里 derive 留下的模板 sha256 指纹（没有这一行就返回 None）。"""
    try:
        head = yaml_path.read_text(encoding="utf-8")[:2048]
    except OSError:
        return None
    match = _FINGERPRINT_RE.search(head)
    return match.group(1) if match else None


def _resolve_template(
    subject_id: str, yaml_path: Path, explicit: Optional[Path]
) -> tuple[Optional[Path], Optional[str]]:
    """找模板文件：显式 --template 优先，否则档案同目录的同名 <id>.md。

    返回 (路径, 文本)；都没有则 (None, None)——调用方负责警告。
    """
    candidates = []
    if explicit is not None:
        if not explicit.exists():
            _die(f"模板文件不存在：{explicit}")
        candidates.append(explicit)
    else:
        candidates.append(yaml_path.parent / f"{subject_id}.md")
    for candidate in candidates:
        if not candidate.exists():
            continue
        try:
            text = candidate.read_text(encoding="utf-8")
        except OSError as exc:
            _die(f"无法读取模板 {candidate}：{exc}")
        if not text.strip():
            _die(f"模板是空文件：{candidate}")
        return candidate, text
    return None, None


# ---------- 主体档案图片导入（交付包 → 运行时） ----------

def _collect_subject_images(path: Path, kind_hint: Optional[str]) -> tuple[list[tuple[str, Path]], list[str]]:
    """收集待导入的槽位图：返回 ((kind, 文件), 跳过说明)。"""
    from charvar import subject_images as subject_image_service

    hits: list[tuple[str, Path]] = []
    skipped: list[str] = []
    if path.is_dir():
        for candidate in sorted(path.iterdir()):
            if not candidate.is_file():
                continue
            kind = subject_image_service.detect_kind(candidate.name)
            if kind is None:
                skipped.append(candidate.name)
                continue
            hits.append((kind, candidate))
        if not hits:
            detail = "、".join(skipped) if skipped else "（目录为空）"
            _die(f"目录里没有可识别的槽位图（character_sheet / headshot / portrait / front / side / behind）：{detail}")
        return hits, skipped
    kind = kind_hint or subject_image_service.detect_kind(path.name)
    if kind is None:
        _die(f"无法从文件名判断槽位类型：{path.name}（用 --kind 指定）")
    return [(kind, path)], skipped


def _import_subject_images(subject_id: str, path: Path, kind_hint: Optional[str] = None) -> dict:
    """把交付包图片装进运行时：落盘 + 生成缩略图 + 建槽位行。返回导入结果。"""
    from charvar import subject_images as subject_image_service

    hits, skipped = _collect_subject_images(path, kind_hint)
    imported: list[dict] = []
    with storage.connect() as conn:
        if storage.get_subject(conn, subject_id) is None:
            _die(f"主体档案不存在：{subject_id}（先 charvar subject add 建档）")
        for kind, file_path in hits:
            try:
                slot = subject_image_service.import_image_file(conn, subject_id, kind, file_path)
            except subject_image_service.SubjectImageError as exc:
                _die(f"导入 {file_path.name} 失败：{exc}")
            imported.append({
                "kind": kind,
                "source_file": str(file_path),
                "file_path": slot.file_path,
                "thumb": str(subject_image_service.thumb_file(subject_id, kind)),
            })
    return {"imported": imported, "skipped": skipped}


# ---------- subject ----------

@subject_app.command("add")
def subject_add(
    path: Path = typer.Argument(..., exists=True, readable=True, help="主体档案 YAML/JSON 文件"),
    overwrite: bool = typer.Option(False, "--overwrite", "-f", help="同 id 覆盖"),
    template: Optional[Path] = typer.Option(None, "--template", help="通用提示词模板 .md（缺省自动找同目录同名 <id>.md）"),
    images: Optional[Path] = typer.Option(None, "--images", help="一并导入交付包图片（目录或单个文件），自动生成缩略图"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出（外部 agent）"),
) -> None:
    """建档，并把通用提示词模板一起入库（模板逐字，不改写）。

    模板来源＝--template 指定的路径，或档案同目录的同名 <id>.md；都没有时只导档案并警告。
    档案与模板是两张表（subjects / subject_templates），两边都入库才算导入完整。
    --images 可同时把交付包里的槽位图装进运行时（落盘 + 缩略图 + 建槽位行）。
    """
    profile = _profile_from_file(path)
    tpl_path, tpl_text = _resolve_template(profile.id, path, template)
    if tpl_text is not None:
        size = len(tpl_text.encode("utf-8"))
        if size > _TEMPLATE_MAX_BYTES:
            _die(f"模板过大（{size} 字节，上限 {_TEMPLATE_MAX_BYTES} 字节）")

    fingerprint = _template_fingerprint(path)
    fp_mismatch = False
    if fingerprint and tpl_text is not None:
        actual = hashlib.sha256(tpl_text.encode("utf-8")).hexdigest()
        fp_mismatch = not actual.startswith(fingerprint)
        if fp_mismatch:
            typer.secho(
                f"警告：档案头的模板指纹 {fingerprint} 与 {tpl_path.name} 实际内容不符"
                f"（实际 {actual[:len(fingerprint)]}）——溯源链已断，请同步更新 yaml 头的 sha256",
                fg=typer.colors.YELLOW,
            )

    with storage.connect() as conn:
        existing = storage.get_subject(conn, profile.id)
        if existing is not None and not overwrite:
            _die(f"主体档案已存在：{profile.id}（--overwrite 覆盖）")
        had_template = storage.get_subject_template(conn, profile.id) is not None
        storage.save_subject(conn, profile, replace=True)
        if tpl_text is not None:
            storage.save_subject_template(conn, profile.id, tpl_text)

    image_result = None
    if images is not None:
        if not images.exists():
            _die(f"图片路径不存在：{images}")
        image_result = _import_subject_images(profile.id, images)

    if json_out:
        payload = {
            "subject_id": profile.id,
            "name": profile.name,
            "template_path": str(tpl_path) if tpl_path else None,
            "template_chars": len(tpl_text) if tpl_text else 0,
            "template_updated": tpl_text is not None,
            "fingerprint_mismatch": fp_mismatch,
        }
        if image_result is not None:
            payload["images"] = image_result
        typer.echo(json.dumps(payload, ensure_ascii=False))
        return
    typer.echo(f"已保存主体档案：{profile.id}（{profile.name}）")
    if tpl_text is not None:
        typer.echo(f"  模板（{len(tpl_text)} 字符，逐字）→ {tpl_path}")
    else:
        message = f"  警告：没有找到模板（{profile.id}.md 不存在），只导入了档案"
        if had_template:
            message += "；DB 里原有的模板保持不变，可能已过期"
        message += "（模板可用 --template 指定，或 PUT /subjects/<id>/template 上传）"
        typer.secho(message, fg=typer.colors.YELLOW)
    if image_result is not None:
        for item in image_result["imported"]:
            typer.echo(f"  图片 {item['kind']} → {item['file_path']}（缩略图 {item['thumb']}）")
        if image_result["skipped"]:
            typer.echo(f"  跳过（非槽位图）：{'、'.join(image_result['skipped'])}")


@subject_image_app.command("import")
def subject_image_import(
    path: Path = typer.Argument(..., exists=True, readable=True, help="图片文件或交付包目录"),
    subject: Optional[str] = typer.Option(None, "--subject", "-s", help="主体 id（缺省取目录名）"),
    kind: Optional[str] = typer.Option(None, "--kind", help="槽位类型（单文件时缺省按文件名推断）"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出（外部 agent）"),
) -> None:
    """把交付包里的槽位图装进运行时：落盘 → 生成缩略图 → 建槽位行。

    目录导入按文件名识别槽位（character_sheet / headshot / portrait / front / side / behind），
    其余文件跳过并在结果里列出。**缩略图随导入一并生成**，网页立刻有预览。
    """
    subject_id = subject or (path.name if path.is_dir() else None)
    if not subject_id:
        _die("缺主体 id：用 --subject <id> 指定")
    result = _import_subject_images(subject_id, path, kind)
    if json_out:
        typer.echo(json.dumps({"subject_id": subject_id, **result}, ensure_ascii=False))
        return
    typer.echo(f"已导入 {subject_id} 的图片：{len(result['imported'])} 张")
    for item in result["imported"]:
        typer.echo(f"  {item['kind']:16s} {item['source_file']} → {item['file_path']}（缩略图 {item['thumb']}）")
    if result["skipped"]:
        typer.echo(f"  跳过（非槽位图）：{'、'.join(result['skipped'])}")


@subject_app.command("list")
def subject_list() -> None:
    with storage.connect() as conn:
        subjects = storage.list_subjects(conn)
    if not subjects:
        typer.echo("（还没有主体档案）")
        return
    for s in subjects:
        typer.echo(f"{s.id}\t{s.name}\t[{s.subject_noun}] trigger={s.trigger_word or '-'}")


@subject_app.command("show")
def subject_show(subject_id: str) -> None:
    with storage.connect() as conn:
        subject = storage.get_subject(conn, subject_id)
    if subject is None:
        _die(f"主体档案不存在：{subject_id}")
    typer.echo(json.dumps(subject.model_dump(), ensure_ascii=False, indent=2))


@subject_app.command("remove")
def subject_remove(subject_id: str) -> None:
    with storage.connect() as conn:
        if not storage.delete_subject(conn, subject_id):
            _die(f"主体档案不存在：{subject_id}")
    typer.echo(f"已删除：{subject_id}")


@subject_app.command("derive")
def subject_derive(
    template: Path = typer.Argument(..., exists=True, readable=True, help="「角色全场景通用提示词模板」.md 文件"),
    subject_id: Optional[str] = typer.Option(None, "--id", help="档案 id（缺省由 LLM 从标题推导 slug）"),
    display_name: Optional[str] = typer.Option(None, "--name", help="显示名（缺省沿用模板标题/正文）"),
    lang: str = typer.Option("zh", "--lang", help="zh=模板原文摘录（默认，可防幻觉核对）/ en=翻译成英文"),
    version_hint: Optional[str] = typer.Option(None, "--version", help="多版本模板时指定要抽取的候选关键词"),
    apply: bool = typer.Option(False, "--apply", help="全链通过后直接入库（缺省只写 presets/subjects/<id>.yaml）"),
    overwrite: bool = typer.Option(False, "--overwrite", "-f", help="同 id 已存在（DB 或 YAML 文件）时覆盖"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出（外部 agent）"),
) -> None:
    """从模板 .md 派生主体档案候选：LLM 抽取 + 引用核对 + 审计（闸门在 charvar/subject_derive.py）。"""
    from charvar import llm as llm_service
    from charvar import settings_service
    from charvar import subject_derive as derive_service

    if lang not in ("zh", "en"):
        _die("lang 只支持 zh/en")
    try:
        template_md = template.read_text(encoding="utf-8")
    except OSError as exc:
        _die(f"无法读取模板 {template}：{exc}")
    if len(template_md) > derive_service._TEMPLATE_MAX_CHARS:
        typer.secho(
            f"警告：模板 {len(template_md)} 字符超过 LLM 输入上限 {derive_service._TEMPLATE_MAX_CHARS}，"
            "超出部分模型看不到（与入库后被静默截断的行为一致）",
            fg=typer.colors.YELLOW,
        )

    with storage.connect() as conn:
        config = settings_service.llm_overrides(conn)
    try:
        outcome = derive_service.derive(
            template_md,
            lang=lang,
            subject_id=subject_id or "",
            name=display_name or "",
            version_hint=version_hint or "",
            config=config,
        )
    except derive_service.DeriveError as exc:
        _die(str(exc))
    except llm_service.LLMError as exc:
        _die(f"LLM 调用失败：{exc}")
    profile = outcome.profile

    presets_subjects = paths.presets_dir() / "subjects"
    yml_path = presets_subjects / f"{profile.id}.yaml"
    with storage.connect() as conn:
        db_conflict = storage.get_subject(conn, profile.id) is not None
    if (db_conflict or yml_path.exists()) and not overwrite:
        where = "DB 与" if db_conflict and yml_path.exists() else "DB" if db_conflict else "presets/subjects"
        _die(f"档案已存在（{where}）：{profile.id}（--overwrite 覆盖）")

    presets_subjects.mkdir(parents=True, exist_ok=True)
    model = llm_service.get_llm_config(config)["model"]
    derive_service.write_profile_yaml(
        yml_path, profile,
        source_name=template.name, source_sha256=_sha256_hex(template_md), model=model, outcome=outcome,
    )
    if apply:
        with storage.connect() as conn:
            storage.save_subject(conn, profile, replace=True)
            # 模板全文一并入库：档案与模板是两张表，只入档案等于导入半套
            storage.save_subject_template(conn, profile.id, template_md)
        typer.echo(f"已入库档案：{profile.id}")
        typer.echo(f"  模板（{len(template_md)} 字符，逐字）→ subject_templates")

    if json_out:
        typer.echo(json.dumps(_derive_summary(outcome, yml_path), ensure_ascii=False))
        return
    typer.echo(f"起草 {outcome.draft_rounds} 轮 · 审计 {outcome.verify_rounds} 轮（{'通过' if outcome.verify_pass else '未通过'}）")
    typer.echo(f"  {outcome.citation_summary()}")
    if outcome.quality_warnings:
        typer.echo("  警告：")
        for warning in outcome.quality_warnings:
            typer.echo(f"    - {warning}")
    typer.echo(f"档案 → {yml_path}" + ("（已入库）" if apply else "（未入库，确认无误后用 subject add 或 --apply）"))


def _sha256_hex(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _derive_summary(outcome, yml_path: Path) -> dict:
    return {
        "profile": outcome.profile.model_dump(),
        "yaml_path": str(yml_path),
        "lang": outcome.lang,
        "draft_rounds": outcome.draft_rounds,
        "verify_rounds": outcome.verify_rounds,
        "verify_pass": outcome.verify_pass,
        "verify_issues": [issue.get("detail") for issue in outcome.verify_issues],
        "citation_misses": [[group, entry] for group, entry in outcome.citation_misses],
        "citation_repaired": [[group, entry] for group, entry in outcome.citation_repaired],
        "quality_warnings": outcome.quality_warnings,
        "notes": outcome.notes,
    }


@subject_app.command("verify")
def subject_verify(
    subject_id: str = typer.Argument(..., help="主体档案 id"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出（外部 agent）"),
) -> None:
    """审计已入库档案与它的模板是否一致（omission/矛盾/违例；通过 exit 0，有问题 exit 1）。"""
    from charvar import llm as llm_service
    from charvar import settings_service
    from charvar import subject_derive as derive_service

    with storage.connect() as conn:
        subject = storage.get_subject(conn, subject_id)
        if subject is None:
            _die(f"主体档案不存在：{subject_id}")
        template = storage.get_subject_template(conn, subject_id)
        if not template:
            _die(f"主体 {subject_id} 没有模板，无法审计（先 PUT /subjects/<id>/template 或网页「主体档案」上传）")
        config = settings_service.llm_overrides(conn)
    try:
        verdict = llm_service.chat_json(
            derive_service.build_verify_messages(subject, template),
            schema=derive_service.VERIFY_SCHEMA,
            schema_name="subject_profile_verify",
            config=config,
        )
    except llm_service.LLMError as exc:
        _die(f"LLM 审计失败：{exc}")
    issues = [i for i in (verdict.get("issues") or []) if (i.get("detail") or "").strip()]
    passed = bool(verdict.get("pass")) and not issues
    if json_out:
        typer.echo(json.dumps({"subject_id": subject_id, "pass": passed, "issues": issues}, ensure_ascii=False))
    else:
        if passed:
            typer.echo(f"审计通过：{subject_id} 与模板一致")
        else:
            typer.echo(f"审计发现问题（{len(issues)} 条）：")
            for issue in issues:
                quote = f"（模板原文：{issue['quote']}）" if (issue.get("quote") or "").strip() else ""
                typer.echo(f"  - [{issue.get('severity') or 'issue'}] {issue.get('detail')}{quote}")
    if not passed:
        raise typer.Exit(1)


@subject_app.command("export")
def subject_export(
    subject_id: str = typer.Argument(..., help="主体档案 id"),
    dir_out: Optional[Path] = typer.Option(None, "--dir", "-o", help="导出目录（默认 presets/subjects）"),
    overwrite: bool = typer.Option(False, "--overwrite", "-f", help="目标文件已存在时覆盖"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出（外部 agent）"),
) -> None:
    """把 DB 里的主体档案快照回仓库：<id>.yaml + <id>.md（模板逐字，无改写）。"""
    import yaml as _yaml

    if dir_out is None:  # 运行时解析：模块导入期的默认值会绕过 CHARVAR_PRESETS_DIR
        dir_out = paths.presets_dir() / "subjects"
    with storage.connect() as conn:
        profile = storage.get_subject(conn, subject_id)
        if profile is None:
            _die(f"主体档案不存在：{subject_id}")
        template_md = storage.get_subject_template(conn, subject_id)

    yml_path = dir_out / f"{profile.id}.yaml"
    md_path = dir_out / f"{profile.id}.md"
    existing = [p for p in (yml_path, *( [md_path] if template_md else [] )) if p.exists()]
    if existing and not overwrite:
        _die(f"目标文件已存在：{existing[0]}（--overwrite 覆盖）")
    dir_out.mkdir(parents=True, exist_ok=True)
    body = _yaml.safe_dump(profile.model_dump(exclude_none=True), allow_unicode=True, sort_keys=False)
    yml_path.write_text(
        f"# 由 `charvar subject export` 导出的 DB 快照（{storage.utcnow()}），模板逐字在同名 .md。\n" + body,
        encoding="utf-8",
    )
    if template_md:
        md_path.write_text(template_md, encoding="utf-8")
    if json_out:
        typer.echo(json.dumps({
            "subject_id": profile.id,
            "yaml_path": str(yml_path),
            "template_path": str(md_path) if template_md else None,
            "template_chars": len(template_md) if template_md else 0,
        }, ensure_ascii=False))
        return
    typer.echo(f"已导出：{yml_path}")
    if template_md:
        typer.echo(f"  模板（{len(template_md)} 字符，逐字）→ {md_path}")
    else:
        typer.secho("  警告：DB 里没有该主体的模板，只导出档案（.md 未写）", fg=typer.colors.YELLOW)


@subject_app.command("prompt")
def subject_prompt(
    kind: Optional[str] = typer.Argument(
        None, help="槽位类型 character_sheet/headshot/portrait/front/side/behind；与 --all 二选一"
    ),
    all_kinds: bool = typer.Option(False, "--all", help="起草全部 6 个槽位（6 次独立 LLM 调用）"),
    material: Optional[str] = typer.Option(
        None, "--material", help="自定义参考资料原文：一段角色描述、character_sheet 文生图提示词、任何资料"
    ),
    material_file: Optional[str] = typer.Option(
        None, "--material-file", help="从文件读参考资料（- 读 stdin）；与 --material 二选一"
    ),
    subject_ref: Optional[str] = typer.Option(
        None, "--subject", help="主体档案：YAML 路径或已入库 id（可选，给了拼【角色档案】块加权）"
    ),
    template: Optional[Path] = typer.Option(
        None, "--template", help="「角色全场景通用提示词模板」.md（缺省链：显式 > 档案同目录同名 <id>.md > DB 模板）"
    ),
    lang: str = typer.Option("any", "--lang", help="zh=强制中文 / en=强制英文 / any=不写语言规定（缺省，输出跟随材料语言）"),
    requirement: Optional[list[str]] = typer.Option(
        None, "--requirement",
        help="用户补充要求（非必填，可重复；最高优先级）：如「不穿鞋」「摘掉墨镜」「加一顶草帽」——涉及本槽位不展示的部位时该槽位自动忽略",
    ),
    apply: bool = typer.Option(False, "--apply", help="起草完写回 DB 槽位草稿（只写 prompt 不动状态机；需主体已入库）"),
    out: Optional[Path] = typer.Option(None, "--out", help="写文件：单槽=文件路径；--all=目录（落 <kind>.txt）"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出（外部 agent）"),
) -> None:
    """起草主体档案 6 槽位的图片提示词（网页「AI 起草」同一条链路，纯文本 LLM 调用）。

    没有主体档案和模板也能用：--material 给一段自定义参考资料即可起草。
    headshot/portrait/front/side/behind 的草稿天然含 <image1>——出图时把 character_sheet 成品图
    `--ref` 进去（ComfyUI 自动切编辑 workflow / OpenRouter 走 i2i 组）。
    """
    from charvar import llm as llm_service
    from charvar import settings_service
    from charvar import subject_images as subject_image_service
    from charvar.llm_prompts import (
        DRAFT_SCHEMA,
        _TEMPLATE_MAX_CHARS,
        draft_subject_image_prompt_messages,
    )

    if lang not in ("zh", "en", "any"):
        _die(f"lang 只支持 zh/en/any，收到：{lang}")
    if kind is None and not all_kinds:
        _die("缺槽位类型：给 <kind>（character_sheet/headshot/portrait/front/side/behind）或 --all")
    if kind is not None and all_kinds:
        _die("<kind> 与 --all 二选一")
    if material and material_file is not None:
        _die("--material 与 --material-file 二选一")

    material_text: Optional[str] = material
    if material_file is not None:
        if material_file == "-":
            material_text = sys.stdin.read()
        else:
            mf = Path(material_file)
            if not mf.exists():
                _die(f"参考资料文件不存在：{mf}")
            try:
                material_text = mf.read_text(encoding="utf-8")
            except OSError as exc:
                _die(f"无法读取参考资料 {mf}：{exc}")

    kinds: list[str]
    if all_kinds:
        kinds = list(subject_image_service.IMAGE_KINDS)
    else:
        try:
            subject_image_service._validate_kind(kind or "")
        except subject_image_service.SubjectImageError as exc:
            _die(str(exc))
        kinds = [kind or ""]

    profile: Optional[SubjectProfile] = None
    yaml_path: Optional[Path] = None
    if subject_ref is not None:
        profile = _resolve_subject(subject_ref)
        probe = Path(subject_ref)
        if probe.exists() and probe.suffix in (".yaml", ".yml", ".json"):
            yaml_path = probe

    # 模板解析链：显式 --template > 档案同目录同名 <id>.md > DB 模板；都没有 → 空
    template_text: Optional[str] = None
    template_source = ""
    if template is not None:
        if not template.exists():
            _die(f"模板文件不存在：{template}")
        template_text = template.read_text(encoding="utf-8")
        if not template_text.strip():
            _die(f"模板是空文件：{template}")
        template_source = str(template)
    else:
        if yaml_path is not None and profile is not None:
            sibling = yaml_path.parent / f"{profile.id}.md"
            if sibling.exists():
                candidate = sibling.read_text(encoding="utf-8")
                if candidate.strip():
                    template_text, template_source = candidate, str(sibling)
        if template_text is None and profile is not None:
            with storage.connect() as conn:
                db_template = storage.get_subject_template(conn, profile.id)
            if db_template and db_template.strip():
                template_text, template_source = db_template, "DB subject_templates"

    if material_text is None and subject_ref is None and template_text is None:
        _die("没有可用的起草材料：--material/--material-file、--subject、--template 至少给一个")
    if template_text and len(template_text) > _TEMPLATE_MAX_CHARS:
        typer.secho(
            f"警告：模板 {len(template_text)} 字符超过起草输入上限 {_TEMPLATE_MAX_CHARS}，"
            "超出部分 LLM 看不到（与网页/入库行为一致）",
            fg=typer.colors.YELLOW,
            err=True,
        )
    # --json 是机器模式：stdout 只有 JSON，状态行全不发（模板过长的警告除外）
    if template_source and not json_out:
        typer.secho(f"模板来源：{template_source}（{len(template_text or '')} 字符）", fg=typer.colors.CYAN, err=True)

    if apply:
        if profile is None:
            _die("--apply 需要主体：用 --subject 给已入库 id 或 YAML 路径")
        with storage.connect() as conn:
            if storage.get_subject(conn, profile.id) is None:
                _die(f"主体 {profile.id} 未入库，--apply 前先 charvar subject add <yaml>")

    with storage.connect() as conn:
        config = settings_service.llm_overrides(conn)

    requirement_text = "\n".join(
        str(x).strip() for x in (requirement or []) if str(x).strip()
    )
    results: list[dict] = []
    for k in kinds:
        messages = draft_subject_image_prompt_messages(
            profile, k, template_text, material=material_text, language=lang,
            requirement=requirement_text,
        )
        try:
            data = llm_service.chat_json(
                messages, config=config, schema=DRAFT_SCHEMA, schema_name="subject_image_prompt", max_tokens=None,
            )
        except llm_service.LLMError as exc:
            _die(f"LLM 起草失败（{k}）：{exc}")
        prompt = str(data.get("prompt") or "").strip()
        if not prompt:
            _die(f"LLM 未返回提示词（{k}）")
        results.append({"kind": k, "prompt": prompt, "db_saved": False})
        if not json_out:
            typer.secho(
                f"已起草 {subject_image_service.KIND_LABELS.get(k, k)}（{k}）：{len(prompt)} 字符",
                fg=typer.colors.GREEN, err=True,
            )

    if apply and profile is not None:
        with storage.connect() as conn:
            for r in results:
                subject_image_service.save_subject_prompt(conn, profile.id, r["kind"], r["prompt"])
                r["db_saved"] = True
        if not json_out:
            typer.secho(f"已写回 DB 槽位草稿：{profile.id} 的 {len(results)} 个槽位", err=True)

    if json_out:
        if all_kinds:
            payload: dict[str, object] = {"language": lang, "items": results}
        else:
            payload = {**results[0], "language": lang}
        if profile is not None:
            payload["subject_id"] = profile.id
        if requirement_text:
            payload["requirement"] = requirement_text
        typer.echo(json.dumps(payload, ensure_ascii=False))
        return

    if out is not None:
        if all_kinds:
            if out.exists() and not out.is_dir():
                _die(f"--out 是文件但 --all 需要目录：{out}")
            out.mkdir(parents=True, exist_ok=True)
            for r in results:
                (out / f"{r['kind']}.txt").write_text(r["prompt"] + "\n", encoding="utf-8")
            if not json_out:
                typer.secho(f"已写入 {len(results)} 个文件 → {out}/<kind>.txt", err=True)
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(results[0]["prompt"] + "\n", encoding="utf-8")
            if not json_out:
                typer.secho(f"已写入 → {out}", err=True)
        return

    # 默认输出：单槽时 stdout 只放提示词本身（可 | 管道接 charvar image --prompt-file -）
    if all_kinds:
        for i, r in enumerate(results):
            if i:
                typer.echo("")
            typer.echo(f"===== {r['kind']} =====")
            typer.echo(r["prompt"])
    else:
        typer.echo(results[0]["prompt"])


@subject_app.command("sheet")
def subject_sheet(
    source_file: Optional[str] = typer.Argument(
        None,
        help="来源文件：kp/raw 提示词文本（.txt/.md）或 charvar extract 的卡片 JSON；缺省或 - 读 stdin",
    ),
    image: Optional[list[str]] = typer.Option(
        None, "--image",
        help="原图路径（可重复，≤4）：垫给多模态 LLM 读角色外观，不进最终提示词；当前模型不支持视觉时用 --model 指定视觉模型",
    ),
    views: int = typer.Option(
        4, "--views",
        help="设定图视图数：4=四视图（默认：左侧放大半身像 + 右侧正面/侧面/背面三个全身）/ "
             "6=六视图（两行三列：上排三个全身 + 下排三个半身像；出图建议 --aspect 4:3）",
    ),
    lang: str = typer.Option(
        "any", "--lang", help="zh=强制中文 / en=强制英文 / any=跟随原提示词语言（缺省）",
    ),
    subject_ref: Optional[str] = typer.Option(
        None, "--subject", help="主体档案（YAML 路径或已入库 id，可选）：人设约束，补全与冲突时以档案为准",
    ),
    requirement: Optional[list[str]] = typer.Option(
        None, "--requirement",
        help="用户补充要求（非必填，可重复给多条；最高优先级）：如「加一顶草帽」「鞋子换成黑色玛丽珍」「不穿鞋」「摘掉墨镜」「改成水彩画风」",
    ),
    model: Optional[str] = typer.Option(
        None, "--model", help="LLM 模型覆盖（用 --image 而当前模型不支持视觉时换成视觉模型）",
    ),
    out: Optional[Path] = typer.Option(None, "--out", help="把提示词写入文件（缺省打印到 stdout）"),
    json_out: bool = typer.Option(False, "--json", help="JSON 输出（prompt/filled/removed/assumptions/warnings/requirement）"),
) -> None:
    """kp/raw 提示词（+可选原图）→ 主体角色设定图（四视图默认 / 六视图可选）文生图提示词；只出提示词，不出图。

    LLM 保留身份/服装/画风事实，去掉场景/摆拍动作/手持道具/镜头构图/氛围光影，
    补全半身提示词缺的下装袜鞋等（与已有设定协调），套进设定板版式：
    四视图（左侧放大正面半身像 + 右侧正/侧/背三个全身）或六视图（两行三列：
    上排三个全身 + 下排三个半身像，出图建议 --aspect 4:3）。
    默认 stdout 只输出提示词本身（可管道接 charvar image），编辑说明写 stderr。
    """
    from charvar import llm as llm_service
    from charvar import settings_service
    from charvar import sheet_prompt

    images = list(image or [])
    if views not in sheet_prompt.VIEW_LAYOUTS:
        supported = "/".join(str(v) for v in sheet_prompt.VIEWS_SUPPORTED)
        _die(f"--views {views} 暂不支持，目前只实现：{supported} 视图")
    if lang not in sheet_prompt.LANGUAGE_CHOICES:
        _die(f"--lang 只支持 {'/'.join(sheet_prompt.LANGUAGE_CHOICES)}，收到：{lang}")
    if len(images) > sheet_prompt.MAX_IMAGES:
        _die(f"--image 最多 {sheet_prompt.MAX_IMAGES} 张")

    if source_file not in (None, "-"):
        src_path = Path(source_file)
        if not src_path.is_file():
            _die(f"来源文件不存在：{src_path}")
        try:
            raw_text = src_path.read_text(encoding="utf-8")
        except OSError as exc:
            _die(f"无法读取来源文件 {src_path}：{exc}")
    elif sys.stdin.isatty():
        _die("要生成设定图提示词的来源提示词：传文件路径或从 stdin 喂入（charvar subject sheet <kp或卡片文件>）")
    else:
        raw_text = sys.stdin.read()
    try:
        source = sheet_prompt.parse_source(raw_text)
    except ValueError as exc:
        _die(str(exc))

    data_urls: list[str] = []
    for item in images:
        img_path = Path(item)
        if not img_path.is_file():
            _die(f"原图不存在：{img_path}")
        try:
            data_urls.append(sheet_prompt.image_data_url(img_path))
        except Exception as exc:  # noqa: BLE001 - 图片损坏要友好报错
            _die(f"原图无法读取（{img_path}）：{exc}")

    profile: Optional[SubjectProfile] = None
    if subject_ref is not None:
        profile = _resolve_subject(subject_ref)

    with storage.connect() as conn:
        config = settings_service.llm_overrides(conn)
    requirement_text = "\n".join(
        str(x).strip() for x in (requirement or []) if str(x).strip()
    )
    try:
        result = sheet_prompt.generate_sheet_prompt(
            source=source,
            views=views,
            lang=lang,
            image_data_urls=data_urls,
            profile=profile,
            requirement=requirement_text,
            model=model,
            config=config,
        )
    except llm_service.LLMError as exc:
        hint = (
            "（--image 需要视觉模型：可用 --model 指定支持视觉的模型）" if data_urls else ""
        )
        _die(f"LLM 调用失败：{exc}{hint}")
    except ValueError as exc:
        _die(f"生成结果不合格：{exc}")

    if json_out:
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
        return

    notes = sheet_prompt.format_notes(result)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(result["prompt"] + "\n", encoding="utf-8")
        typer.secho(f"已写入 → {out}", fg=typer.colors.GREEN, err=True)
        typer.secho(notes, err=True)
        return
    typer.secho(notes, err=True)
    typer.echo(result["prompt"])


# ---------- presets ----------

@presets_app.command("list")
def presets_list() -> None:
    presets = list_presets()
    if not presets:
        _die("没有找到任何预设（presets/*.yaml）")
    for p in presets:
        typer.echo(f"{p['name']}\t{p['type']}\tv{p['version']}\t{p['count']} 条")


@presets_app.command("show")
def presets_show(
    name: str,
    limit: int = typer.Option(10, "--limit", help="变体最多显示条数"),
) -> None:
    try:
        preset = load(name)
    except PresetError as exc:
        _die(str(exc))
    from charvar.composer import expand_matrix

    typer.echo(f"name: {preset.name}  type: {preset.type}  version: {preset.version}")
    typer.echo("master_template:")
    typer.echo(f"  {preset.master_template}")
    typer.echo("suffix_template:")
    typer.echo(f"  {preset.suffix_template}")
    typer.echo(f"backgrounds({len(preset.backgrounds)}): {', '.join(preset.backgrounds)}")
    typer.echo(f"lighting({len(preset.lighting)}): {', '.join(preset.lighting)}")
    from charvar.preset_loader import ListPreset

    variants = preset.variants if isinstance(preset, ListPreset) else expand_matrix(preset)
    typer.echo(f"variants: {len(variants)} 条")
    for v in variants[:limit]:
        typer.echo(f"  - {v.id}: {v.text[:96]}…")
    if len(variants) > limit:
        typer.echo(f"  …（其余 {len(variants) - limit} 条省略）")


# ---------- gen ----------

@app.command()
def gen(
    subject: str = typer.Option(..., "--subject", "-s", help="主体档案 id，或 YAML/JSON 文件路径"),
    preset: str = typer.Option("q21_default_30", "--preset", "-p"),
    outfit: Optional[str] = typer.Option(None, "--outfit", help="服饰家族名（服饰库 studio 条目，如 stockings_8），与预设笛卡尔积"),
    outfit_order: str = typer.Option("outfit_first", "--outfit-order", help="组合顺序：outfit_first（默认，每件服饰连播全部动作）/pose_first"),
    hairstyle: Optional[str] = typer.Option(None, "--hairstyle", help="发型预设名（presets/hairstyles/），与预设笛卡尔积；层级 动作→发型→服饰"),
    seed: int = typer.Option(0, "--seed"),
    count: Optional[int] = typer.Option(None, "--count", help="None=预设全部"),
    sampling: str = typer.Option("all", "--sampling", help="all/first/random"),
    randomize_background: bool = typer.Option(True, "--random-bg/--no-bg", help="随机背景"),
    randomize_lighting: bool = typer.Option(True, "--random-light/--no-light", help="随机光照"),
    fixed_background: Optional[str] = typer.Option(None, "--fixed-bg"),
    fixed_lighting: Optional[str] = typer.Option(None, "--fixed-light"),
    separator: str = typer.Option(" ", "--separator"),
    out: Path = typer.Option(paths.out_dir(), "--out", "-o"),
    format: str = typer.Option("all", "--format", help="all/txt/jsonl/captions/comfyui"),
    comfy_url: Optional[str] = typer.Option(None, "--comfy-url", help="默认 COMFYUI_HOST/COMFYUI_PORT 组装"),
    workflow: Optional[str] = typer.Option(None, "--workflow", help="workflows 目录里的名称或 workflow JSON 路径（同名 .mapping.json 搭配）"),
    negative_prompt: Optional[str] = typer.Option(None, "--negative-prompt", help="注入负向提示词（mapping 用 field=negative_prompt）"),
    wait: bool = typer.Option(False, "--wait/--no-wait", help="等待每条执行完成并记录输出文件名（默认只排队）"),
    save_run: bool = typer.Option(True, "--save/--no-save", help="保存生成历史到 SQLite"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """一键生成 N 条变体提示词并导出。"""
    profile = _resolve_subject(subject)
    try:
        preset_obj = load(preset)
    except PresetError as exc:
        _die(str(exc))
    if hairstyle or outfit:
        from charvar.sticker_policy import is_sticker_preset

        if is_sticker_preset(preset_obj):
            _die("sticker 预设（带字表情包）不支持服饰/发型组合：图片文案与服饰段语义冲突")
        try:
            # 层级固定 动作→发型→服饰：发型层先并、服饰层后并
            if hairstyle:
                hairstyle_obj = hairstyle_service.load_hairstyle(hairstyle)
                preset_obj = hairstyle_service.combine(preset_obj, hairstyle_obj)
            if outfit:
                outfit_obj = outfit_service.load_outfit(outfit)
                preset_obj = outfit_service.combine(preset_obj, outfit_obj, outfit_order)
        except PresetError as exc:
            _die(str(exc))
    if sampling not in ("all", "first", "random"):
        _die("sampling 只支持 all/first/random")

    req = GenerateRequest(
        subject_id=profile.id,
        subject=profile,
        preset=preset_obj.name,
        seed=seed,
        count=count,
        sampling=sampling,  # type: ignore[arg-type]
        randomize_background=randomize_background,
        randomize_lighting=randomize_lighting,
        fixed_background=fixed_background,
        fixed_lighting=fixed_lighting,
        separator=separator,
    )
    try:
        from charvar.composer import generate as _compose

        result = _compose(profile, preset_obj, req)
    except (ValueError, PresetError) as exc:
        _die(str(exc))

    if save_run:
        with storage.connect() as conn:
            storage.save_run(conn, result)

    out_dir = out / f"{profile.id}_{seed}"
    if out_dir.exists():
        # 同目录重复生成：追加时间戳避免覆盖
        from datetime import datetime as _dt

        stamp = _dt.now().strftime("%H%M%S")
        out_dir = out / f"{profile.id}_{seed}_{stamp}"
    out_dir.mkdir(parents=True, exist_ok=True)
    text_path = out_dir / "prompts.txt"
    jsonl_path = out_dir / "prompts.jsonl"
    captions_dir = out_dir / "captions"

    formats = [format]
    if format == "all":
        formats = ["txt", "jsonl", "captions"]

    if "txt" in formats:
        txt_exporter.write(result, text_path)
    if "jsonl" in formats:
        jsonl_exporter.write(result, jsonl_path)
    if "captions" in formats:
        captions_exporter.write_dir(result, captions_dir)
    if format == "comfyui":
        if not workflow:
            _die("--format comfyui 需要 --workflow（workflows 目录里的名称或 workflow JSON 路径）")
        try:
            workflow_data, mapping_data = comfyui_exporter.load_workflow_pair(workflow)
        except FileNotFoundError as exc:
            _die(str(exc))
        except (json.JSONDecodeError, yaml.YAMLError, ValueError) as exc:
            _die(f"workflow/mapping 无效：{exc}")
        overrides = {"negative_prompt": negative_prompt} if negative_prompt is not None else {}
        submissions = comfyui_exporter.submit(
            result,
            workflow_data,
            mapping_data,
            comfy_url=comfy_url,
            overrides=overrides,
            wait=wait,
        )
        failed = [s for s in submissions if not s.get("ok")]
        (out_dir / "comfy_submissions.json").write_text(
            json.dumps(submissions, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if save_run:
            with storage.connect() as conn:
                storage.save_comfy_submissions(conn, result.run_id, submissions)
        typer.echo(f"ComfyUI 提交：成功 {len(submissions) - len(failed)} / 失败 {len(failed)}")
        if wait and failed:
            for s in failed:
                typer.secho(f"  #{s.get('index'):03d} {s.get('error')}", fg=typer.colors.RED)

    if json_out:
        typer.echo(result.model_dump_json())
    else:
        first = result.items[0]
        typer.echo(f"生成 {len(result.items)} 条 → {out_dir}")
        typer.echo(f"  run_id: {result.run_id}")
        typer.echo(f"  第 1 条：{first.prompt[:120]}…")
        if "captions" in formats:
            typer.echo(f"  captions → {captions_dir}")


@app.command()
def serve(
    port: int = typer.Option(8710, "--port"),
    host: str = typer.Option("127.0.0.1", "--host"),
) -> None:
    """启动 Web 管理端（等价 python -m web.app）。"""
    import uvicorn

    from web.app import app as webapp

    uvicorn.run(webapp, host=host, port=port, log_level="info")


# ---------- overlay（贴字后处理） ----------

@app.command("overlay")
def overlay_cmd(
    run_id: str = typer.Argument(..., help="run_id（历史记录里的生成轮次）"),
    overlay: str = typer.Option(..., "--overlay", "-l", help="贴字预设名（presets/overlays/）"),
    text_from: str = typer.Option(
        "outfit_label", "--text-from",
        help="outfit_label（服饰组合的中文 label）/ pose_tag / variant_id / fixed",
    ),
    text: Optional[str] = typer.Option(None, "--text", help="固定文本（--text-from fixed 时）"),
    items: Optional[str] = typer.Option(None, "--items", help="只处理这些条目序号（逗号分隔；缺省全部）"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出"),
) -> None:
    """对已生成 run 贴字（PIL 后处理；产物落 labeled/，原图不动）。"""
    if text_from not in overlay_service.TEXT_SOURCES:
        _die(f"text_from 只支持 {'/'.join(overlay_service.TEXT_SOURCES)}")
    indexes = None
    if items:
        try:
            indexes = [int(v) for v in str(items).split(",") if v.strip()]
        except ValueError:
            _die("--items 需要逗号分隔的条目序号（如 --items 0,1,2）")
    try:
        with storage.connect() as conn:
            info = overlay_service.apply_overlay(
                conn,
                run_id,
                overlay=overlay,
                text_from=text_from,
                fixed=text,
                items=indexes,
            )
    except PresetError as exc:
        _die(str(exc))
    if json_out:
        typer.echo(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        typer.echo(f"贴字 {len(info['applied'])} 张（overlay={info['overlay']} · text_from={text_from}）")
        for s in info["skipped"]:
            typer.echo(f"  跳过 #{s['item_index']:03d}：{s['reason']}")
        if info["applied"]:
            typer.echo(f"产物目录：{info['applied'][0]['labeled_url'].rsplit('/', 1)[0]}".replace("/assets/labeled/", "/labeled/"))


# ---------- extract（提示词提取卡片） ----------

@app.command("extract")
def extract_cmd(
    text_file: Optional[str] = typer.Argument(
        None, help="帖子原文纯文本文件（.txt/.md/任意文本）；缺省或 - 读 stdin",
    ),
    signature: str = typer.Option(
        "remove", "--signature",
        help="文本模式的签名/落款处理：remove=删掉所有签名要求（缺省）/ replace=统一换成 JingWei_AI / keep=原样",
    ),
    image: Optional[list[Path]] = typer.Option(
        None, "--image",
        help="图片路径（图无提示词时反推提示词；可重复 ≤4 张，同一对象多角度/细节一起反推；与帖子原文二选一）：需视觉模型，当前模型不支持视觉时用 --model 指定",
    ),
    lang: str = typer.Option(
        "en", "--lang",
        help="图片反推模式 raw_prompt 的语言：en=英文（缺省）/ zh=中文；keypoints_prompt 恒为中文",
    ),
    model: Optional[str] = typer.Option(
        None, "--model", help="LLM 模型覆盖（--image 需要视觉模型时指定）",
    ),
) -> None:
    """从帖子原文提取生成提示词，或从无提示词的图片（1~4 张）反推提示词；出结构化卡片 JSON（title/tags/kind/raw_prompt/keypoints_prompt）。"""
    from charvar import llm as llm_service
    from charvar import prompt_extract
    from charvar import settings_service

    if image:
        if text_file not in (None, "-"):
            _die("--image 与帖子原文二选一：给图片时不要再传原文文件")
        if lang not in prompt_extract.IMAGE_LANGUAGES:
            _die(f"--lang 只支持 {'/'.join(prompt_extract.IMAGE_LANGUAGES)}")
        if len(image) > prompt_extract.MAX_IMAGES:
            _die(f"--image 最多 {prompt_extract.MAX_IMAGES} 张")
        data_urls: list[str] = []
        for item in image:
            if not item.is_file():
                _die(f"图片不存在：{item}")
            try:
                data_urls.append(prompt_extract.image_data_url(item))
            except Exception as exc:  # noqa: BLE001 - 图片损坏要友好报错
                _die(f"图片无法读取（{item}）：{exc}")
        with storage.connect() as conn:
            config = settings_service.llm_overrides(conn)
        try:
            card = prompt_extract.extract_card_from_image(
                image_data_urls=data_urls, lang=lang, model=model, config=config
            )
        except llm_service.LLMError as exc:
            _die(f"LLM 调用失败：{exc}（--image 需要视觉模型：可用 --model 指定支持视觉的模型）")
        except ValueError as exc:
            _die(f"反推结果不合格：{exc}")
        typer.echo(json.dumps(card, ensure_ascii=False, indent=2))
        return

    if signature not in prompt_extract.SIGNATURE_MODES:
        _die(f"--signature 只支持 {'/'.join(prompt_extract.SIGNATURE_MODES)}")
    if text_file not in (None, "-"):
        text = Path(text_file).read_text(encoding="utf-8")
    elif sys.stdin.isatty():
        _die("要提取的帖子原文：传文件路径或从 stdin 喂入（charvar extract <原文.txt）")
    else:
        text = sys.stdin.read()
    if not text.strip():
        _die("输入文本为空")
    with storage.connect() as conn:
        config = settings_service.llm_overrides(conn)
    try:
        card = prompt_extract.extract_card(
            text=text, signature=signature, model=model, config=config
        )
    except llm_service.LLMError as exc:
        _die(f"LLM 调用失败：{exc}")
    except ValueError as exc:
        _die(f"提取结果不合格：{exc}")
    typer.echo(json.dumps(card, ensure_ascii=False, indent=2))


# ---------- classify / polish / prompt apply-standard（JSON 入参的 LLM 文本通路） ----------

def _read_json_object(
    payload_file: Optional[str], *, tty_hint: str, expect_hint: str, require_prompt: bool = False,
) -> dict:
    """JSON 对象入参（文件路径 / - 或缺省读 stdin）；不合法直接 _die（exit 1）。"""
    if payload_file not in (None, "-"):
        try:
            raw_text = Path(payload_file).read_text(encoding="utf-8")
        except OSError as exc:
            _die(f"读不到输入文件：{exc}")
    elif sys.stdin.isatty():
        _die(f"{tty_hint}：传 JSON 文件路径或从 stdin 喂入")
    else:
        raw_text = sys.stdin.read()
    if not raw_text.strip():
        _die("输入为空")
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        _die(f"输入不是合法 JSON：{exc}")
    if not isinstance(payload, dict):
        _die(f"输入 JSON 必须是对象（{expect_hint}）")
    if require_prompt and not str(payload.get("prompt") or "").strip():
        _die(f"输入 JSON 必须带 prompt 字段（{expect_hint}）")
    return payload


@app.command("classify")
def classify_cmd(
    payload_file: Optional[str] = typer.Argument(
        None, help="JSON 文件（text/raw_prompt/keypoints_prompt/hints）；缺省或 - 读 stdin",
    ),
) -> None:
    """帖子级结构化分类：post_type/model/subject/style/layout/needs_reference/facets…"""
    from charvar import llm as llm_service
    from charvar import post_classify
    from charvar import settings_service

    payload = _read_json_object(
        payload_file,
        tty_hint="要分类的输入",
        expect_hint="text/raw_prompt/keypoints_prompt/hints",
    )
    with storage.connect() as conn:
        config = settings_service.llm_overrides(conn)
    try:
        result = post_classify.classify_post(payload=payload, config=config)
    except llm_service.LLMError as exc:
        _die(f"LLM 调用失败：{exc}")
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


# ---------- polish（参考图编辑指令润色，x-post MIX 用） ----------

@app.command("polish")
def polish_cmd(
    payload_file: Optional[str] = typer.Argument(
        None, help="JSON 文件（prompt/op/op_label/base_label/refs）；缺省或 - 读 stdin",
    ),
    model: Optional[str] = typer.Option(None, "--model", help="LLM 模型覆盖"),
) -> None:
    """润色参考图编辑指令：底图 + 参考图的编辑出图指令 → 更清楚、更可执行（保留全部图号引用）。"""
    from charvar import llm as llm_service
    from charvar import prompt_polish
    from charvar import settings_service

    payload = _read_json_object(
        payload_file,
        tty_hint="要润色的编辑指令 JSON（charvar polish <payload.json>）",
        expect_hint="要润色的编辑指令",
        require_prompt=True,
    )
    with storage.connect() as conn:
        config = settings_service.llm_overrides(conn)
    try:
        result = prompt_polish.polish(payload, model=model, config=config)
    except llm_service.LLMError as exc:
        _die(f"LLM 调用失败：{exc}")
    except ValueError as exc:
        _die(f"润色失败：{exc}")
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


# ---------- prompt apply-standard（按标准改写提示词，x-post 标准模块用） ----------

@prompt_app.command("apply-standard")
def prompt_apply_standard_cmd(
    payload_file: Optional[str] = typer.Argument(
        None, help="JSON 文件（prompt / standards / requirement / target_model）；缺省或 - 读 stdin",
    ),
    model: Optional[str] = typer.Option(None, "--model", help="LLM 模型覆盖"),
) -> None:
    """按 1~N 条标准改写提示词（原提示词 + 标准 + 要求 → 新版提示词）。"""
    from charvar import llm as llm_service
    from charvar import prompt_standard
    from charvar import settings_service

    payload = _read_json_object(
        payload_file,
        tty_hint="要按标准改写的 JSON（charvar prompt apply-standard <payload.json>）",
        expect_hint="原提示词",
        require_prompt=True,
    )
    with storage.connect() as conn:
        config = settings_service.llm_overrides(conn)
    try:
        result = prompt_standard.apply_standard(payload, model=model, config=config)
    except llm_service.LLMError as exc:
        _die(f"LLM 调用失败：{exc}")
    except ValueError as exc:
        _die(f"改写失败：{exc}")
    typer.echo(json.dumps(result, ensure_ascii=False, indent=2))


# ---------- recipes（视频配方执行器） ----------

@recipes_app.command("list")
def recipes_list() -> None:
    from charvar import recipes as recipes_service

    items = recipes_service.list_recipes()
    if not items:
        _die("没有找到任何配方（presets/recipes/*.yaml）")
    for r in items:
        if r.get("error"):
            typer.secho(f"{r['name']}　配置错误：{r['error']}", fg=typer.colors.RED)
            continue
        steps = " → ".join(f"{s['label']}({s['kind']})" + ("［manual］" if s["manual"] else "") for s in r["steps"])
        typer.echo(f"{r['name']}　{r['title'] or '-'}　类别 {r['category']}　步骤：{steps}")


@recipes_app.command("status")
def recipes_status(
    run_id: Optional[str] = typer.Argument(None, help="配方 run_id；缺省列最近运行"),
    json_out: bool = typer.Option(False, "--json"),
) -> None:
    """查看配方运行状态（缺省 = 列最近 20 次）。"""
    from charvar import recipes as recipes_service

    if run_id:
        try:
            state = recipes_service.read_state(run_id)
        except PresetError as exc:
            _die(str(exc))
        states = [state]
    else:
        states = []
        for row in recipes_service.list_recipe_runs()[:20]:
            states.append(recipes_service.read_state(row["recipe_run_id"]))
        if not states:
            typer.echo("（还没有配方运行：先 charvar recipes run <配方名>）")
    if json_out:
        typer.echo(json.dumps([s.model_dump() for s in states], ensure_ascii=False, indent=2))
        return
    for state in states:
        typer.echo(f"{state.recipe_run_id}　{state.status}　种子 {state.seed}")
        for st in state.steps:
            mark = {"pending": "·", "done": "✓", "failed": "✗"}.get(st.status, "?")
            line = f"  {mark} {st.label}（{st.kind}）{st.status}"
            if st.note:
                line += f"　{st.note}"
            typer.echo(line)


@recipes_app.command("run")
def recipes_run(
    name: str = typer.Argument(..., help="配方名（presets/recipes/<name>.yaml）"),
    seed: Optional[int] = typer.Option(None, "--seed", help="种子（缺省 = 配方级 seed）"),
    image_backend: Optional[str] = typer.Option(
        None, "--image-backend", help="运行级生图后端：comfyui/openrouter/dreamina（缺省=跟随默认链）"
    ),
    image_model: Optional[str] = typer.Option(
        None, "--image-model", help="运行级生图模型（openrouter 模型 id / 即梦模型名；缺省=跟随默认链）"
    ),
    image_resolution: Optional[str] = typer.Option(
        None, "--image-resolution", help="运行级生图分辨率（comfyui 1k/2k；openrouter/即梦按模型枚举字面值）"
    ),
    image_quality: Optional[str] = typer.Option(
        None, "--image-quality", help="运行级生图质量（仅 OpenRouter；缺省=跟随默认链）"
    ),
    video_backend: Optional[str] = typer.Option(
        None, "--video-backend", help="运行级生视频后端：openrouter/dreamina（缺省 openrouter）"
    ),
    video_model: Optional[str] = typer.Option(None, "--video-model", help="运行级生视频模型（缺省=跟随默认链）"),
    video_resolution: Optional[str] = typer.Option(
        None, "--video-resolution", help="运行级生视频分辨率（按模型枚举字面值，如 768p）"
    ),
    continue_run: bool = typer.Option(False, "--continue", help="继续该配方最近一次未完成的运行（人工过目后；用 manifest 存量参数，flags 无效）"),
    json_out: bool = typer.Option(False, "--json", help="状态以 JSON 输出"),
) -> None:
    """启动 / 继续一次配方运行。状态落 data/generated/recipe_runs/<id>/manifest.json。

    运行级生成参数（--image-* / --video-*）只在首次 run 生效并落入 manifest；
    优先级 运行级显式 > 步级显式 > 设置页/env 默认链。想换参数 = 重新跑一次新运行。"""
    from charvar import recipes as recipes_service

    gen: Optional[recipes_service.GenParams] = None
    if any(v is not None for v in (image_backend, image_model, image_resolution, image_quality,
                                   video_backend, video_model, video_resolution)):
        gen = recipes_service.GenParams(
            image=recipes_service.GenImageParams(
                backend=image_backend, model=image_model,
                resolution=image_resolution, quality=image_quality,
            ),
            video=recipes_service.GenVideoParams(
                backend=video_backend, model=video_model, resolution=video_resolution,
            ),
        )
    with storage.connect() as conn:
        try:
            if continue_run:
                # 「最近一次未完成」按字面语义：跳过已完成的跑（时间倒序里最新的一条
                # 可能已经跑完 —— 多跑并行时应落到下一个 waiting 的跑上）。
                runs = [
                    r for r in recipes_service.list_recipe_runs()
                    if r["recipe"] == name and r["status"] != "done"
                ]
                if not runs:
                    _die(f"配方 {name} 没有可继续的运行（先不带 --continue 跑一次）")
                state = recipes_service.advance_state(conn, runs[0]["recipe_run_id"])
            else:
                state = recipes_service.start_run(conn, name, seed=seed, gen=gen)
        except PresetError as exc:
            _die(str(exc))
    if json_out:
        typer.echo(json.dumps(state.model_dump(), ensure_ascii=False, indent=2))
        return
    typer.echo(f"配方运行 {state.recipe_run_id}　状态：{state.status}")
    for st in state.steps:
        mark = {"pending": "·", "done": "✓", "failed": "✗"}.get(st.status, "?")
        line = f"  {mark} {st.label}（{st.kind}）{st.status}"
        if st.note:
            line += f"　{st.note}"
        typer.echo(line)
    if state.status == "waiting":
        typer.echo("→ 停在人工检查点：过目/推送成品后执行 charvar recipes run %s --continue" % name)


# ---------- image（图片） ----------

def _read_prompt(prompt: Optional[str], prompt_file: Optional[str]) -> str:
    """``--prompt`` 与 ``--prompt-file`` 二选一；``--prompt-file -`` 读 stdin。"""
    if prompt is not None and prompt_file is not None:
        _die("--prompt 与 --prompt-file 只能给一个")
    if prompt is None and prompt_file is None:
        _die("需要 --prompt 或 --prompt-file")
    if prompt is not None:
        return prompt
    if prompt_file == "-":
        return sys.stdin.read()
    path = Path(prompt_file).expanduser()
    if not path.exists():
        _die(f"提示词文件不存在：{path}")
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        _die(f"无法读取提示词文件 {path}：{exc}")
    return ""  # pragma: no cover - _die 已抛异常


def _run_adhoc(req, json_out: bool) -> None:
    """跑一次生图并输出结果（--json 时 stdout 只有 JSON）。"""
    from charvar import adhoc as adhoc_service

    try:
        result = adhoc_service.generate(req)
    except adhoc_service.AdhocError as exc:
        _die(str(exc))
    except Exception as exc:  # noqa: BLE001 - 网络/后端异常转友好提示
        _die(f"{type(exc).__name__}: {exc}")
        return
    if json_out:
        typer.echo(result.model_dump_json())
        return
    if result.status == "queued":
        typer.echo(f"已入队（ComfyUI prompt_id={result.prompt_id}）")
        typer.echo(f"  manifest → {result.manifest_path}")
        return
    typer.echo(f"完成：{result.image_path}")
    typer.echo(f"  后端：{result.provider}  尺寸：{result.width}×{result.height}  seed：{result.seed}")
    if result.model:
        typer.echo(f"  模型：{result.model}")
    if result.background or result.output_format:
        parts = []
        if result.background:
            parts.append(f"背景 {result.background}")
        if result.output_format:
            parts.append(f"格式 {result.output_format}")
        if result.background == "transparent":
            parts.append("透明通道 ✓" if result.has_alpha else "⚠ 产物无透明通道")
        typer.echo(f"  {'  '.join(parts)}")
    if result.cost is not None:
        typer.echo(f"  费用：{result.cost}")
    typer.echo(f"  manifest → {result.manifest_path}")


@image_app.command("comfyui")
def image_comfyui(
    prompt: Optional[str] = typer.Option(None, "--prompt", help="图片提示词"),
    prompt_file: Optional[str] = typer.Option(
        None, "--prompt-file", help="提示词文件（- 表示读 stdin）"
    ),
    ref: Optional[list[str]] = typer.Option(
        None, "--ref", help="参考图路径，可重复（最多 4 张）"
    ),
    aspect: str = typer.Option("3:4", "--aspect", help="画幅：1:1/3:4/4:5/16:9/4:3/9:16/9:20/2:3/3:2/21:9"),
    resolution: str = typer.Option("1k", "--resolution", help="分辨率档：1k/2k"),
    seed: int = typer.Option(0, "--seed", help="采样种子（0 = 固定复现；换种子出不同图）"),
    negative: Optional[str] = typer.Option(None, "--negative", help="负向提示词（空串 = 明确不用）"),
    workflow: Optional[str] = typer.Option(
        None, "--workflow", help="workflows 目录里的名称或 workflow JSON 路径"
    ),
    comfy_url: Optional[str] = typer.Option(None, "--comfy-url", help="默认 COMFYUI_HOST/COMFYUI_PORT 组装"),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="另外落一份到这个路径"),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="等待出图完成（默认）；--no-wait 只入队回 prompt_id"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """用本机 ComfyUI 出图（提示词 + 可选参考图 → 一张图）。"""
    from charvar import adhoc as adhoc_service

    req = adhoc_service.AdhocRequest(
        prompt=_read_prompt(prompt, prompt_file),
        backend="comfyui",
        negative_prompt=negative,
        reference_paths=[Path(p).expanduser() for p in (ref or [])],
        aspect_ratio=aspect,
        resolution=resolution,
        seed=seed,
        comfy_url=comfy_url,
        workflow=workflow,
        wait=wait,
        out=out,
    )
    _run_adhoc(req, json_out)


@image_app.command("openrouter")
def image_openrouter(
    prompt: Optional[str] = typer.Option(None, "--prompt", help="图片提示词"),
    prompt_file: Optional[str] = typer.Option(
        None, "--prompt-file", help="提示词文件（- 表示读 stdin）"
    ),
    ref: Optional[list[str]] = typer.Option(
        None, "--ref", help="参考图路径，可重复（最多 4 张）"
    ),
    aspect: str = typer.Option("3:4", "--aspect", help="画幅：1:1/3:4/4:5/16:9/4:3/9:16/9:20/2:3/3:2/21:9"),
    resolution: str = typer.Option(
        "", "--resolution", help="分辨率：1k/2k 或模型声明枚举值（512/1K/1.5K/2K/4K…）；空 = 设置页/env/模型默认（muse-image-2 → 4K）"
    ),
    seed: int = typer.Option(0, "--seed", help="采样种子（0 = 固定复现；换种子出不同图）"),
    model: Optional[str] = typer.Option(
        None, "--model", help="模型 slug（默认按模式取设置页 / OP_IMAGE_T2I_MODEL、OP_IMAGE_I2I_MODEL）"
    ),
    quality: Optional[str] = typer.Option(
        None, "--quality", help="质量档（模型声明支持才生效；空 = 设置页/env 模式默认）"
    ),
    background: str = typer.Option(
        "", "--background", help="背景处理 auto/transparent/opaque（空或 auto = 不发送；transparent 出透明无背景图，模型声明才生效）"
    ),
    output_format: str = typer.Option(
        "", "--output-format", help="输出格式 png/jpeg/webp/gif/svg（模型声明枚举内才生效；空 = 设置页/模型默认 png；transparent 自动选 png/webp）"
    ),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="另外落一份到这个路径"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """用 OpenRouter 在线生图（提示词 + 可选参考图 → 一张图）。

    做无背景贴纸/表情包：--background transparent（自动选 png/webp 输出）。
    """
    from charvar import adhoc as adhoc_service

    req = adhoc_service.AdhocRequest(
        prompt=_read_prompt(prompt, prompt_file),
        backend="openrouter",
        reference_paths=[Path(p).expanduser() for p in (ref or [])],
        aspect_ratio=aspect,
        resolution=resolution,
        seed=seed,
        model=model,
        quality=quality,
        background=background.strip(),
        output_format=output_format.strip(),
        out=out,
    )
    _run_adhoc(req, json_out)


@image_app.command("dreamina")
def image_dreamina(
    prompt: Optional[str] = typer.Option(None, "--prompt", help="图片提示词"),
    prompt_file: Optional[str] = typer.Option(
        None, "--prompt-file", help="提示词文件（- 表示读 stdin）"
    ),
    ref: Optional[list[str]] = typer.Option(
        None, "--ref", help="参考图路径，可重复（最多 4 张，走 i2i）"
    ),
    aspect: str = typer.Option("3:4", "--aspect", help="画幅：1:1/3:4/4:5/16:9/4:3/9:16/9:20/2:3/3:2/21:9（charvar 10 档；即梦按模型枚举拦）"),
    resolution: str = typer.Option(
        "", "--resolution", help="分辨率档 1K/1.5K/2K/4K 按模型；空 = 设置页/env（DREAMINA_IMAGE_RESOLUTION）默认 2K"
    ),
    model: Optional[str] = typer.Option(
        None, "--model", help="即梦画布模型 id（seedream_4.x/5.x 等，`charvar image models` 查）；空 = 设置页/env（DREAMINA_IMAGE_MODEL）默认 seedream_4.7"
    ),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="另外落一份到这个路径"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """用即梦（Dreamina）官方 CLI 出图（需已 dreamina login；不暴露 seed，消耗即梦积分）。"""
    from charvar import adhoc as adhoc_service

    req = adhoc_service.AdhocRequest(
        prompt=_read_prompt(prompt, prompt_file),
        backend="dreamina",
        reference_paths=[Path(p).expanduser() for p in (ref or [])],
        aspect_ratio=aspect,
        resolution=resolution,
        model=model,
        out=out,
    )
    _run_adhoc(req, json_out)


@image_app.command("models")
def image_models(
    transparent: bool = typer.Option(
        False, "--transparent", help="只列 background 支持 transparent 的模型（能出无背景透明图）"
    ),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """列 OpenRouter 可用的生图模型（附 background / output_format 枚举）。"""
    from charvar import openrouter_image

    try:
        models = openrouter_image.model_choices()
    except openrouter_image.OpenRouterImageError as exc:
        _die(f"读 OpenRouter 模型清单失败：{exc}")
        return
    if transparent:
        models = [
            m for m in models if "transparent" in [str(v).lower() for v in (m.get("backgrounds") or [])]
        ]
    if json_out:
        typer.echo(json.dumps(models, ensure_ascii=False))
        return
    for model in models:
        typer.echo(f"{model['id']}\t{model['name']}")
        extras = []
        if model.get("backgrounds"):
            extras.append(f"background: {', '.join(str(v) for v in model['backgrounds'])}")
        if model.get("output_formats"):
            extras.append(f"output_format: {', '.join(str(v) for v in model['output_formats'])}")
        if extras:
            typer.echo(f"    {'；'.join(extras)}")


# ---------- video（视频） ----------

def _run_video(req, json_out: bool, *, timeout_s: float, poll_interval: float) -> None:
    """跑一次视频生成并输出结果（--json 时 stdout 只有 JSON）。"""
    from charvar import adhoc_video as adhoc_video_service

    try:
        result = adhoc_video_service.generate(req, poll_interval=poll_interval, timeout_s=timeout_s)
    except adhoc_video_service.AdhocVideoTimeout as exc:
        _die(f"超时未完成（作业还在跑）：{exc}\n  可稍后用网页「视频」页续查，或重跑等待")
        return
    except adhoc_video_service.AdhocVideoError as exc:
        _die(str(exc))
        return
    except Exception as exc:  # noqa: BLE001 - 网络/后端异常转友好提示
        _die(f"{type(exc).__name__}: {exc}")
        return
    if json_out:
        typer.echo(result.model_dump_json())
        return
    if result.status == "pending":
        typer.echo(f"已提交（job_id={result.job_id}）")
        typer.echo(f"  manifest → {result.manifest_path}")
        return
    typer.echo(f"完成：{result.video_path}")
    typer.echo(f"  模型：{result.model or ''}  {result.resolution or ''} {result.duration or ''}s {result.aspect_ratio}")
    if result.cost is not None:
        typer.echo(f"  费用：${result.cost:.4f}")
    typer.echo(f"  用时：{result.duration_ms / 1000:.1f}s  manifest → {result.manifest_path}")


@video_app.command("openrouter")
def video_openrouter(
    prompt: Optional[str] = typer.Option(None, "--prompt", help="视频提示词"),
    prompt_file: Optional[str] = typer.Option(
        None, "--prompt-file", help="提示词文件（- 表示读 stdin）"
    ),
    ref: Optional[list[str]] = typer.Option(
        None, "--ref", help="参考图路径，可重复（最多 4 张；input_references 参考生成）"
    ),
    video_ref: Optional[list[str]] = typer.Option(
        None, "--video-ref", help="参考视频路径，可重复（≤2 条 mp4/mov/webm；Seedance gen2+ 才接）"
    ),
    audio: Optional[str] = typer.Option(
        None, "--audio", help="音频参考路径（1 条 mp3/m4a/wav/ogg；heygen avatar 系对口型：视频时长=音频时长）"
    ),
    first_frame: Optional[str] = typer.Option(
        None, "--first-frame", help="首帧图路径（1 张；图生视频 frame_images，主体一致性靠它）"
    ),
    aspect: str = typer.Option("9:16", "--aspect", help="画幅：随所选模型枚举（heygen：21:9/16:9/4:3/1:1/3:4/9:16）"),
    duration: Optional[int] = typer.Option(
        None, "--duration", help="时长秒数（整数；默认不发送 = 跟随 provider；heygen 支持 5–15）"
    ),
    resolution: Optional[str] = typer.Option(
        None, "--resolution", help="分辨率档（480p/768p/2K…；默认不发送 = 跟随 provider）"
    ),
    seed: int = typer.Option(0, "--seed", help="采样种子（0 = 固定复现；换种子出不同片）"),
    model: Optional[str] = typer.Option(
        None, "--model", help="模型 slug（默认设置页 / OP_VIDEO_MODEL，兜底 heygen/heygen-video-1）"
    ),
    timeout: float = typer.Option(900.0, "--timeout", help="轮询超时秒数（默认 900）"),
    poll_interval: float = typer.Option(5.0, "--poll-interval", help="轮询间隔秒数（默认 5）"),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="另外落一份到这个路径"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """用 OpenRouter 出一段视频（提示词 + 可选首帧/参考图 → 一段 MP4；异步作业）。

    测试默认模型 heygen/heygen-video-1（按秒计费，便宜档 480p $0.02/s）。
    """
    from charvar import adhoc_video as adhoc_video_service

    req = adhoc_video_service.VideoRequest(
        prompt=_read_prompt(prompt, prompt_file),
        backend="openrouter",
        reference_paths=[Path(p).expanduser() for p in (ref or [])],
        reference_video_paths=[Path(p).expanduser() for p in (video_ref or [])],
        audio_path=Path(audio).expanduser() if audio else None,
        first_frame=Path(first_frame).expanduser() if first_frame else None,
        aspect_ratio=aspect,
        duration=duration,
        resolution=resolution,
        seed=seed,
        model=model,
        wait=True,
        out=out,
    )
    _run_video(req, json_out, timeout_s=timeout, poll_interval=poll_interval)


@video_app.command("dreamina")
def video_dreamina(
    prompt: Optional[str] = typer.Option(None, "--prompt", help="视频提示词"),
    prompt_file: Optional[str] = typer.Option(
        None, "--prompt-file", help="提示词文件（- 表示读 stdin）"
    ),
    ref: Optional[list[str]] = typer.Option(
        None, "--ref", help="参考图路径，可重复（≤4；即梦走全能参考 multimodal2video）"
    ),
    video_ref: Optional[list[str]] = typer.Option(
        None, "--video-ref", help="参考视频路径，可重复（≤2 条 mp4/mov/mpeg/webm；即梦全能参考）"
    ),
    first_frame: Optional[str] = typer.Option(
        None, "--first-frame", help="首帧图路径（1 张；即梦 image2video；与 --ref/--video-ref 不可同给）"
    ),
    aspect: str = typer.Option(
        "",
        "--aspect",
        help="画幅：1:1/3:4/16:9/4:3/9:16/21:9（即梦视频仅 6 档）；空 = 跟随：image2video 按首帧推断，text 走即梦默认 16:9",
    ),
    duration: Optional[int] = typer.Option(
        None, "--duration", help="时长秒数（整数；空 = 5s；2.0 系 4–15s）"
    ),
    resolution: Optional[str] = typer.Option(
        None, "--resolution", help="分辨率档（字面值按模型目录，如 seedance 系 720p/1080p/4k）；空 = 720p"
    ),
    model: Optional[str] = typer.Option(
        None, "--model", help="即梦画布模型 id（seedance_2.x/happyhorse/wan，`charvar video models` 查）；空 = 设置页/env 默认 seedance_2.0_fast_vip"
    ),
    timeout: float = typer.Option(900.0, "--timeout", help="轮询超时秒数（默认 900）"),
    poll_interval: float = typer.Option(5.0, "--poll-interval", help="轮询间隔秒数（默认 5）"),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="另外落一份到这个路径"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """用即梦（Dreamina）官方 CLI 出一段视频（需已 dreamina login；不暴露 seed，消耗即梦积分）。

    默认模型 seedance_2.0_fast_vip（720p / 4–15s，最低价档）。
    子命令按输入自动分派：纯文生 = text2video，首帧 = image2video，
    参考图/参考视频 = multimodal2video（全能参考）。
    """
    from charvar import adhoc_video as adhoc_video_service

    req = adhoc_video_service.VideoRequest(
        prompt=_read_prompt(prompt, prompt_file),
        backend="dreamina",
        reference_paths=[Path(p).expanduser() for p in (ref or [])],
        reference_video_paths=[Path(p).expanduser() for p in (video_ref or [])],
        first_frame=Path(first_frame).expanduser() if first_frame else None,
        aspect_ratio=aspect,
        duration=duration,
        resolution=resolution,
        model=model,
        wait=True,
        out=out,
    )
    _run_video(req, json_out, timeout_s=timeout, poll_interval=poll_interval)


@video_app.command("models")
def video_models(
    refresh: bool = typer.Option(False, "--refresh", help="忽略本地缓存，强制拉取最新目录（openrouter 专用）"),
    provider: str = typer.Option("openrouter", "--provider", help="目录来源：openrouter（在线目录）或 dreamina（即梦静态枚举表）"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """列视频模型及其合法枚举（时长/分辨率/画幅随供应商）。

    提交前先跑这个：时长／分辨率／画幅超枚举会在提交阶段被拒，
    而 OpenRouter 视频按秒计费，提交成功就开始计费；即梦按积分计费。
    """
    if provider == "dreamina":
        from charvar import dreamina_video

        if json_out:
            typer.echo(json.dumps(dreamina_video.model_list(), ensure_ascii=False))
            return
        for model in dreamina_video.model_list():
            typer.echo(
                f"{model['id']}\t{'/'.join(model['resolutions'])}\t"
                f"{model['durations'][0]}-{model['durations'][1]}s\t{'/'.join(model['ratios'])}"
                + ("\tVIP-only" if model["vip_only"] else "")
            )
        return
    if provider != "openrouter":
        _die(f"未知供应商：{provider}（支持 openrouter / dreamina）")
        return
    from charvar import openrouter_video

    try:
        data = openrouter_video.list_models(force_refresh=refresh)
    except openrouter_video.OpenRouterVideoError as exc:
        _die(f"读 OpenRouter 视频模型目录失败：{exc}")
        return

    if json_out:
        typer.echo(json.dumps(data, ensure_ascii=False))
        return

    items = [m for m in (data.get("data") or []) if isinstance(m, dict)]
    if not items:
        typer.echo("（目录为空）")
        return
    for model in items:
        model_id = str(model.get("id") or "").strip()
        if not model_id:
            continue
        typer.echo(f"{model_id}\t{str(model.get('name') or model_id)}")
        for label, key in (
            ("时长", "supported_durations"),
            ("分辨率", "supported_resolutions"),
            ("画幅", "supported_aspect_ratios"),
        ):
            values = model.get(key)
            if isinstance(values, list) and values:
                typer.echo(f"    {label}：{', '.join(str(v) for v in values)}")
        pricing = openrouter_video.pricing_hints(model)
        if pricing:
            typer.echo(f"    价格：{'、'.join(pricing)}")
        typer.echo("")


# ---------- upscale(放大：SeedVR2 / ffmpeg；视频+图片) ----------

def _run_upscale(
    req, json_out: bool, *, timeout_s: float, poll_interval: float
) -> None:
    """跑一次放大并输出结果（--json 时 stdout 只有 JSON）。"""
    from charvar import adhoc_upscale as adhoc_upscale_service

    try:
        result = adhoc_upscale_service.generate(req, poll_interval=poll_interval, timeout_s=timeout_s)
    except adhoc_upscale_service.UpscaleTimeout as exc:
        _die(f"超时未完成（作业还在跑）：{exc}\n  可稍后用网页「放大」页续查，或重跑等待")
        return
    except adhoc_upscale_service.UpscaleError as exc:
        _die(str(exc))
        return
    except Exception as exc:  # noqa: BLE001 - 网络/后端异常转友好提示
        _die(f"{type(exc).__name__}: {exc}")
        return
    if json_out:
        typer.echo(result.model_dump_json())
        return
    if result.status == "pending":
        typer.echo(f"已提交（job_id={result.job_id}）")
        typer.echo(f"  manifest → {result.manifest_path}")
        return
    if result.media == "image":
        typer.echo(f"完成：{result.image_path}")
        if result.passthrough:
            typer.echo(
                f"  源长边 {max(result.source_width, result.source_height)} "
                f"已达目标 {result.target}，原样返回（未放大）"
            )
        else:
            typer.echo(
                f"  {result.source_width}×{result.source_height} → {result.width}×{result.height}"
                f"（×{result.multiplier:.2f}，{result.target}）"
            )
        if result.seed is not None:
            typer.echo(f"  seed：{result.seed}")
    else:
        typer.echo(f"完成：{result.video_path}")
        if result.passthrough:
            typer.echo(f"  源短边 {result.source_short} 已达目标 {result.target_short}，原样返回（未放大）")
        else:
            typer.echo(
                f"  {result.source_short}p → {result.target_short}p（×{result.multiplier:.2f}）"
                f"  输出 {result.width}×{result.height}"
            )
    typer.echo(f"  用时：{result.duration_ms / 1000:.1f}s  manifest → {result.manifest_path}")


def _upscale_req(
    backend: str,
    input_path: str,
    target: Optional[str],
    workflow: Optional[str],
    out: Optional[Path],
    seed: Optional[int] = None,
):
    from charvar import adhoc_upscale as adhoc_upscale_service

    return adhoc_upscale_service.UpscaleRequest(
        backend=backend,
        input_path=Path(input_path).expanduser(),
        target=target or "",
        workflow=workflow,
        seed=seed,
        wait=True,
        out=out,
    )


@upscale_app.command("comfyui")
def upscale_comfyui(
    input_path: str = typer.Argument(..., help="输入视频或图片路径（媒体按魔数自动判别）"),
    target: Optional[str] = typer.Option(
        None, "--target", help="目标档位：视频 720p/1080p/4k（短边）；图片 2k/4k（约 4MP/8MP 面积）。缺省按媒体走设置页默认"
    ),
    workflow: Optional[str] = typer.Option(
        None, "--workflow", help="SeedVR2 放大 workflow 名（data/workflows/ 里的名称；默认按媒体走设置页/兜底）"
    ),
    seed: Optional[int] = typer.Option(
        None, "--seed", help="仅图片 comfyui 生效：显式采样 seed；缺省随机 15 位大种子"
    ),
    timeout: float = typer.Option(1800.0, "--timeout", help="轮询超时秒数（默认 1800）"),
    poll_interval: float = typer.Option(5.0, "--poll-interval", help="轮询间隔秒数（默认 5）"),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="另外落一份到这个路径"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """用 ComfyUI 的 SeedVR2 workflow 放大一段视频或一张图片（画质修复；异步作业，阻塞到成品）。

    放大倍数按「目标短边/源短边」（视频）或「目标长边/源长边」（图片）自动算并注入
    workflow；源已达标时原样复制返回、不入队。图片的 seed 缺省随机 15 位大种子。
    """
    from charvar import adhoc_upscale as adhoc_upscale_service

    req = _upscale_req("comfyui", input_path, target, workflow, out, seed)
    _run_upscale(req, json_out, timeout_s=timeout, poll_interval=poll_interval)


@upscale_app.command("ffmpeg")
def upscale_ffmpeg(
    input_path: str = typer.Argument(..., help="输入视频或图片路径（媒体按魔数自动判别）"),
    target: Optional[str] = typer.Option(
        None, "--target", help="目标档位：视频 720p/1080p/4k（短边）；图片 2k/4k（约 4MP/8MP 面积）。缺省按媒体走设置页默认"
    ),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="另外落一份到这个路径"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """用本机 FFmpeg 快速放大一段视频或一张图片（lanczos 插值：视频重编码 / 图片 PNG）。

    源已达标时原样复制返回。
    """
    from charvar import adhoc_upscale as adhoc_upscale_service

    req = _upscale_req("ffmpeg", input_path, target, None, out)
    _run_upscale(req, json_out, timeout_s=0.0, poll_interval=0.0)


# ---------- tts（语音） ----------

def _run_tts(req, json_out: bool) -> None:
    """跑一次语音合成并输出结果（--json 时 stdout 只有 JSON）。"""
    from charvar import adhoc_tts as adhoc_tts_service

    try:
        result = adhoc_tts_service.generate(req)
    except adhoc_tts_service.AdhocTtsError as exc:
        _die(str(exc))
        return
    except Exception as exc:  # noqa: BLE001 - 网络/后端异常转友好提示
        _die(f"{type(exc).__name__}: {exc}")
        return
    if json_out:
        typer.echo(result.model_dump_json())
        return
    typer.echo(f"完成：{result.audio_path}")
    typer.echo(f"  模型：{result.model or ''}  voice：{result.voice or '（provider 默认）'}  {result.response_format or 'pcm'}")
    if result.duration_s is not None:
        typer.echo(f"  时长：{result.duration_s:.1f}s · {result.size_bytes} 字节")
    if result.cost is not None:
        typer.echo(f"  预计：${result.cost:.4f}")
    typer.echo(f"  用时：{result.duration_ms / 1000:.1f}s  manifest → {result.manifest_path}")


@tts_app.command("openrouter")
def tts_openrouter(
    prompt: Optional[str] = typer.Option(None, "--prompt", help="要朗读的文本"),
    prompt_file: Optional[str] = typer.Option(None, "--prompt-file", help="文本文件（- 表示读 stdin）"),
    voice: str = typer.Option("", "--voice", help="voice 标识（空 = 目录枚举第一项兜底；用 charvar tts models 查清单）"),
    model: Optional[str] = typer.Option(
        None, "--model", help="模型 slug（默认设置页 / OP_TTS_MODEL，兜底 heygen/heygen-voice-1-turbo:free）"
    ),
    output_format: str = typer.Option(
        "", "--format", help="输出格式 mp3/pcm（空 = 自动协商；heygen 只出 pcm、minimax 只出 mp3，给错会自动换档重试）"
    ),
    timeout: float = typer.Option(300.0, "--timeout", help="HTTP 超时秒数（默认 300）"),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="另外落一份到这个路径"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """用 OpenRouter 出一段语音（文本 → 音频；同步，一次请求直接返回）。

    默认模型 heygen/heygen-voice-1-turbo:free（免费，10 个默认 voice）。
    HeyGen 系 5000 字符上限在提交前拦截；语音落盘为 wav（裸 PCM 自动封装）或 mp3。
    """
    from charvar import adhoc_tts as adhoc_tts_service

    req = adhoc_tts_service.TtsRequest(
        text=_read_prompt(prompt, prompt_file),
        backend="openrouter",
        voice=voice,
        model=model,
        response_format=output_format,
        out=out,
    )
    _run_tts(req, json_out)


@tts_app.command("models")
def tts_models(
    refresh: bool = typer.Option(False, "--refresh", help="忽略本地缓存，强制拉取最新目录"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """列 OpenRouter 可用的语音模型及其 voice 枚举。

    提交前先跑这个：voice 超枚举会被拒（404），枚举非空的模型 voice 必填
    （空值会自动用第一项兜底）。
    """
    from charvar import openrouter_tts

    try:
        data = openrouter_tts.list_models(force_refresh=refresh)
    except openrouter_tts.OpenRouterTtsError as exc:
        _die(f"读 OpenRouter 语音模型目录失败：{exc}")
        return

    if json_out:
        typer.echo(json.dumps(data, ensure_ascii=False))
        return

    items = [m for m in (data.get("data") or []) if isinstance(m, dict)]
    if not items:
        typer.echo("（目录为空）")
        return
    for model in items:
        model_id = str(model.get("id") or "").strip()
        if not model_id:
            continue
        typer.echo(f"{model_id}\t{str(model.get('name') or model_id)}")
        voices = [str(v) for v in (model.get("supported_voices") or []) if isinstance(v, (str, int))]
        if voices:
            shown = voices[:12]
            suffix = f"…（共 {len(voices)} 个）" if len(voices) > len(shown) else ""
            typer.echo(f"    voice：{', '.join(shown)}{suffix}")
        rate = (model.get("pricing") or {}).get("prompt")
        if rate is not None:
            try:
                per_million = float(rate) * 1_000_000
                price = "免费" if per_million == 0 else f"${per_million:.2f}/百万字符"
                typer.echo(f"    价格：{price}")
            except (TypeError, ValueError):
                pass
        typer.echo("")


# ---------- music（音乐） ----------

def _run_music(req, json_out: bool) -> None:
    """跑一次音乐生成并输出结果（--json 时 stdout 只有 JSON）。"""
    from charvar import adhoc_music as adhoc_music_service

    try:
        result = adhoc_music_service.generate(req)
    except adhoc_music_service.AdhocMusicError as exc:
        _die(str(exc))
        return
    except Exception as exc:  # noqa: BLE001 - 网络/后端异常转友好提示
        _die(f"{type(exc).__name__}: {exc}")
        return
    if json_out:
        typer.echo(result.model_dump_json())
        return
    typer.echo(f"完成：{result.audio_path}")
    typer.echo(f"  模型：{result.model or ''}  seed：{result.seed_sent if result.seed_sent is not None else '（未发送）'}")
    if result.transcript:
        typer.echo(f"  transcript：{result.transcript}")
    if result.text_content:
        snippet = result.text_content.strip()
        typer.echo(f"  说明：{snippet[:200]}{'…' if len(snippet) > 200 else ''}")
    if result.duration_s is not None:
        typer.echo(f"  时长：{result.duration_s:.1f}s · {result.size_bytes} 字节")
    if result.cost_real is not None:
        typer.echo(f"  实收：${result.cost_real:.4f}")
    elif result.cost is not None:
        typer.echo(f"  预计：${result.cost:.4f}")
    typer.echo(f"  用时：{result.duration_ms / 1000:.1f}s  manifest → {result.manifest_path}")


@music_app.command("openrouter")
def music_openrouter(
    prompt: Optional[str] = typer.Option(None, "--prompt", help="乐曲描述（流派/节奏/乐器/是否人声/歌词）"),
    prompt_file: Optional[str] = typer.Option(None, "--prompt-file", help="提示词文件（- 表示读 stdin）"),
    model: Optional[str] = typer.Option(
        None, "--model", help="模型 slug（默认设置页 / OP_MUSIC_MODEL，兜底 google/lyria-3-clip-preview）"
    ),
    seed: str = typer.Option("", "--seed", help="复现用整数种子（空 = 不发送；Lyria 声明支持 seed）"),
    timeout: float = typer.Option(600.0, "--timeout", help="HTTP 超时秒数（默认 600，整曲生成可能要几分钟）"),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="另外落一份到这个路径"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """用 OpenRouter 出一段音乐（文本 → mp3；chat/completions 流式，同步一步到终态）。

    默认模型 google/lyria-3-clip-preview（30 秒片段 $0.04/条；pro 整曲 $0.08）。
    产物按魔数嗅探落盘（Lyria 实测完整 MP3）；裸流（pcm16 等）第一期不支持。
    歌词/流派/节奏都写在提示词里。
    """
    from charvar import adhoc_music as adhoc_music_service

    req = adhoc_music_service.MusicRequest(
        prompt=_read_prompt(prompt, prompt_file),
        backend="openrouter",
        model=model,
        seed=seed,
        out=out,
    )
    _run_music(req, json_out)


@music_app.command("models")
def music_models(
    refresh: bool = typer.Option(False, "--refresh", help="忽略本地缓存，强制拉取最新目录"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """列 OpenRouter 声明音频输出的模型（output_modalities=audio）。"""
    from charvar import openrouter_music

    try:
        data = openrouter_music.list_models(force_refresh=refresh)
    except openrouter_music.OpenRouterMusicError as exc:
        _die(f"读 OpenRouter 音乐模型目录失败：{exc}")
        return

    if json_out:
        typer.echo(json.dumps(data, ensure_ascii=False))
        return

    items = [m for m in (data.get("data") or []) if isinstance(m, dict)]
    if not items:
        typer.echo("（目录为空）")
        return
    for model in items:
        model_id = str(model.get("id") or "").strip()
        if not model_id:
            continue
        typer.echo(f"{model_id}\t{str(model.get('name') or model_id)}")
        params = [str(p) for p in (model.get("supported_parameters") or [])]
        if params:
            typer.echo(f"    参数：{', '.join(params)}")
        try:
            estimate = openrouter_music.estimate_cost(model_id)
        except Exception:  # noqa: BLE001 - 预估只是展示，目录异常不阻断列表
            estimate = None
        if estimate is not None:
            typer.echo(f"    预计：${estimate:.2f}/次（实收回写流末 usage.cost）")
        typer.echo("")


# ---------- gif（动画 GIF） ----------

def _run_gif(req, json_out: bool) -> None:
    """跑一次 GIF 生成并输出结果（--json 时 stdout 只有 JSON）。"""
    from charvar import adhoc_gif as adhoc_gif_service

    try:
        result = adhoc_gif_service.generate(req)
    except adhoc_gif_service.AdhocGifError as exc:
        _die(str(exc))
        return
    except Exception as exc:  # noqa: BLE001 - 网络/后端异常转友好提示
        _die(f"{type(exc).__name__}: {exc}")
        return
    if json_out:
        typer.echo(result.model_dump_json())
        return
    typer.echo(f"完成：{result.gif_path}")
    if result.image_count > 1:
        typer.echo(f"  共 {result.image_count} 张：")
        for path in result.gif_paths:
            typer.echo(f"    {path}")
    typer.echo(
        f"  模型：{result.model or ''}  seed：{result.seed_sent if result.seed_sent is not None else '（未发送）'}"
        f"  帧数：{result.frames_actual}{f'（请求 {result.frame_count}）' if result.frame_count else ''}"
    )
    typer.echo(f"  尺寸：{result.size_bytes} 字节  用时：{result.duration_ms / 1000:.1f}s")
    if result.cost_real is not None:
        typer.echo(f"  实收：${result.cost_real:.4f}")
    typer.echo(f"  manifest → {result.manifest_path}")


@gif_app.command("openrouter")
def gif_openrouter(
    prompt: Optional[str] = typer.Option(None, "--prompt", help="动画描述（场景/动作/循环方式）"),
    prompt_file: Optional[str] = typer.Option(None, "--prompt-file", help="提示词文件（- 表示读 stdin）"),
    model: Optional[str] = typer.Option(
        None, "--model", help="模型 slug（默认设置页 / OP_GIF_MODEL，兜底 openai/gpt-image-2.6-flare）"
    ),
    frames: Optional[int] = typer.Option(None, "--frames", help="动画帧数（2-64；缺省不发送，约 9 帧）"),
    frame_ms: Optional[int] = typer.Option(None, "--frame-ms", help="帧展示时长毫秒（20-2000；缺省不发送，约 200ms）"),
    aspect_ratio: str = typer.Option("", "--aspect-ratio", help="画幅比例（值须在模型枚举内；空 = 不发送）"),
    background: str = typer.Option("", "--background", help="背景处理 auto/transparent/opaque（空或 auto = 不发送；transparent 对 gif 可能被拒自动降级）"),
    images: Optional[int] = typer.Option(None, "--images", help="一次出几张（1-10；>1 按整张 sheet 计费×N）"),
    quality: Optional[str] = typer.Option(None, "--quality", help="质量档（目录声明才发送）"),
    seed: str = typer.Option("", "--seed", help="复现用整数种子（空 = 不发送；目录声明 seed 的模型才发）"),
    reference: Optional[list[str]] = typer.Option(None, "--reference", "-r", help="参考图路径（≤4 张，i2i 动画化）"),
    timeout: float = typer.Option(300.0, "--timeout", help="HTTP 超时秒数（默认 300，多帧渲染比单张图慢）"),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="另外落一份到这个路径"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """用 OpenRouter 出一张动画 GIF（文本 → gif；同步一步到终态）。

    默认模型 openai/gpt-image-2.6-flare（快档；sunburst 细节更多）。触发 = 请求体
    output_format: "gif"；帧全画在一张 sprite sheet 上（固定像素预算），画幅只发
    枚举比例不发像素 size。参考图只当图发，不做锚定分工。
    """
    from charvar import adhoc_gif as adhoc_gif_service

    reference_paths = [Path(p).expanduser() for p in (reference or [])]
    req = adhoc_gif_service.GifRequest(
        prompt=_read_prompt(prompt, prompt_file),
        backend="openrouter",
        model=model,
        frame_count=frames,
        frame_duration_ms=frame_ms,
        aspect_ratio=aspect_ratio.strip(),
        background=background.strip(),
        n=images,
        quality=quality,
        seed=seed,
        reference_paths=reference_paths,
        out=out,
    )
    _run_gif(req, json_out)


@gif_app.command("models")
def gif_models(
    refresh: bool = typer.Option(False, "--refresh", help="忽略本地缓存，强制拉取最新目录"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出到终端"),
) -> None:
    """列 OpenRouter 声明 GIF 输出的模型（output_format 枚举含 gif）。"""
    from charvar import openrouter_image

    try:
        items = openrouter_image.list_gif_models(force_refresh=refresh)
    except openrouter_image.OpenRouterImageError as exc:
        _die(f"读 OpenRouter GIF 模型目录失败：{exc}")
        return

    if json_out:
        typer.echo(json.dumps(items, ensure_ascii=False))
        return

    if not items:
        typer.echo("（目录为空）")
        return
    for model in items:
        model_id = str(model.get("id") or "").strip()
        if not model_id:
            continue
        typer.echo(f"{model_id}\t{str(model.get('name') or model_id)}")
        params = model.get("supported_parameters") or {}
        formats = params.get("output_format", {}).get("values") or []
        backgrounds = params.get("background", {}).get("values") or []
        typer.echo(f"    output_format：{', '.join(str(v) for v in formats)}")
        if backgrounds:
            typer.echo(f"    background：{', '.join(str(v) for v in backgrounds)}")
        typer.echo("")


# ---------- pose（姿势库） ----------

@pose_app.command("import")
def pose_import_cmd(
    source: str = typer.Argument("", help="下载目录（缺省 data/poses/pose-db-01/；目录名必须是登记的库 id）"),
) -> None:
    """把磁盘下载目录灌进 pose_images 表（幂等；先跑 scripts/download_pose_db.py --source <库id>）。

    库 id 取目录名（data/poses/pose-db-02 → pose-db-02），必须已在
    poses.POSE_SOURCES 登记过。
    """
    from charvar import poses as poses_service

    directory = Path(source) if source else None
    source_id = directory.name if directory else poses_service.SOURCE_ID
    if source and source_id not in poses_service.POSE_SOURCES:
        _die(
            f"没有登记这个姿势库：{source_id}（known={'/'.join(poses_service.POSE_SOURCES)}；"
            "先在 charvar/poses.py 的 POSE_SOURCES 加一行）"
        )
    try:
        info = poses_service.import_catalog(storage.connect(), source_id, directory)
    except poses_service.PoseError as exc:
        _die(str(exc))
    typer.echo(
        f"姿势库已导入：{info['images']} 张图 · {info['poses']} 个动作（source={info['source']}）"
    )


@pose_app.command("import-studio")
def pose_import_studio_cmd() -> None:
    """presets/poses/studio/ 镜像逐条 → 自建文本动作行（source_id=studio，无图）。

    文本动作库（display_type=text）：动作描述即锚，无姿势参考图。DB 是运行时
    真源，镜像只是重建快照：pose_images 幂等 upsert；pose_actions 已有描述整条
    跳过（不覆盖用户编辑 —— 用户层，同 costume import-studio 语义）。
    """
    from charvar import poses as poses_service

    with storage.connect() as conn:
        try:
            data = poses_service.import_studio(conn)
        except poses_service.PoseError as exc:
            _die(str(exc))
    typer.echo(
        f"自建文本动作：镜像 {data['poses']} 条 · 描述新增 {data['added']}，"
        f"跳过（已有描述）{data['skipped']}"
    )


@pose_app.command("list")
def pose_list_cmd(
    source: str = typer.Option("", "--source", help="按库 id 过滤（pose-db-01/…）"),
    line: str = typer.Option("", "--line", help="按系統原文过滤"),
    category: str = typer.Option("", "--category", help="按分類原文过滤"),
    query: str = typer.Option("", "--q", "--query", help="按动作名/编号/id 过滤"),
    json_out: bool = typer.Option(False, "--json", help="以 JSON 输出"),
) -> None:
    """浏览姿势库（按动作分组，多库全量）。"""
    from charvar import poses as poses_service

    with storage.connect() as conn:
        data = poses_service.list_poses(conn, line=line, category=category, q=query)
    if source:
        data["poses"] = [p for p in data["poses"] if p["source"] == source]
    if json_out:
        typer.echo(json.dumps(data, ensure_ascii=False, indent=1))
        return
    poses = data["poses"]
    if not poses:
        _die("姿势库为空 —— 先跑 scripts/download_pose_db.py，再 charvar pose import")
    src_list = " / ".join(s["id"] + f"（{s['zh']}）" for s in data["sources"])
    typer.echo(f"共 {len(poses)} 个动作（sources={src_list}；--source <id> 可单库过滤）")
    for p in poses:
        angles = " / ".join(im["angle"] for im in p["images"])
        typer.echo(
            f"[{p['source']}]\t{p['number']}\t{p['pose_id']}\t[{p['line']} · {p['category'] or '-'}]"
            f" {p['title']}　视角：{angles}"
        )


@pose_app.command("action")
def pose_action_cmd(
    pose_id: str = typer.Argument(..., help="动作 id，如 full_sexy_P001"),
    angle: str = typer.Option("", "--angle", help="视角（原文，缺省正面）"),
    source: str = typer.Option("", "--source", help="库 id（缺省 pose-db-01）"),
    set_text: Optional[str] = typer.Option(
        None, "--set", help="写入/更新该动作视角的动作描述（空串 = 清掉）"
    ),
    json_out: bool = typer.Option(False, "--json", help="以 JSON 输出"),
) -> None:
    """读/写单个动作某视角的动作描述（pose_actions 表，库×动作×视角 键）。"""
    from charvar import poses as poses_service

    if not source:
        source = poses_service.SOURCE_ID
    with storage.connect() as conn:
        try:
            data = (
                poses_service.set_pose_action(conn, pose_id, angle, set_text, source_id=source)
                if set_text is not None
                else poses_service.pose_action(conn, pose_id, angle, source)
            )
        except poses_service.PoseError as exc:
            _die(str(exc))
    if json_out:
        typer.echo(json.dumps(data, ensure_ascii=False, indent=1))
        return
    text = data["action_text"] if data["action_text"].strip() else "（空 —— 该动作这个视角还没写描述）"
    typer.echo(f"{data['pose_id']} · {data['angle']}")
    typer.echo(text)


@pose_app.command("prompt")
def pose_prompt_cmd(
    pose_id: str = typer.Argument(..., help="动作 id，如 full_sexy_P001"),
    angle: str = typer.Option("", "--angle", help="视角（原文，缺省正面）"),
    source: str = typer.Option("", "--source", help="库 id（缺省 pose-db-01；depth 库的参考句按深度图措辞）"),
    subject: Optional[str] = typer.Option(None, "--subject", help="主体档案 id（--run 必填；上半身动作用 headshot 槽位，缺则回退 front）"),
    subject2: Optional[str] = typer.Option(None, "--subject2", help="双人动作的第二主体 id（2人絡み 才有效）"),
    costume: Optional[str] = typer.Option(None, "--costume", help="服饰库条目 id（如 SPR-0001；加 <image3> 服饰参考，双人动作暂不支持；无图条目走文本锚）"),
    face: Optional[str] = typer.Option(None, "--face", help="人脸库条目 id（支持唯一前缀与 source/id 前缀；face/styling 条目即身份锚，与 --subject/--subject2 互斥，双人动作暂不支持）"),
    body_lock_text: list[str] = typer.Option([], "--body-lock", help="体形锚句（英文短句，可多次；仅 --face 生效——有主体档案时走档案 body_lock）"),
    run: bool = typer.Option(False, "--run", help="拼好的提示词直接出图（adhoc 通路）"),
    backend: str = typer.Option("comfyui", "--backend", help="comfyui / openrouter / dreamina"),
    aspect: str = typer.Option("", "--aspect", help="画幅：3:4/1:1/16:9/…（缺省 = 动作声明的默认画幅，没有则 3:4）"),
    resolution: str = typer.Option("1k", "--resolution", help="分辨率档：1k/2k（或 OpenRouter 模型枚举）"),
    seed: int = typer.Option(0, "--seed", help="0 = 固定复现；换种子出不同图"),
    negative: Optional[str] = typer.Option(None, "--negative", help="负向提示词（空串 = 明确不用）"),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="另外落一份到这个路径"),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="等待出图完成（默认）"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出（提示词不回显）"),
) -> None:
    """按动作描述拼 demo 结构的姿势编辑提示词并可选出图。

    <image1> = 主体档案槽位图（角色锚定：上半身动作取 headshot，缺则回退 front；
    全身/双人取 front），<image2> = 姿势参考图（--source 选库：线稿/深度图，
    role=pose 语义）；构图句/背景句/禁令句按库线型（全身/半身/双人）取版本。
    无图纯文本动作（自建库 studio）走文本锚：动作描述即全部动作锚，refs 里不占槽位。
    --face <face_id> 时 <image1> = 人脸库条目（face/styling 条目即身份锚，
    与 --subject/--subject2 互斥，双人动作不支持；体形锚用 --body-lock 手给）。
    """
    from charvar import adhoc as adhoc_service
    from charvar import costumes as costumes_service
    from charvar import faces as faces_service
    from charvar import paths
    from charvar import pose_prompt as pose_prompt_module
    from charvar import poses as poses_service

    if face and (subject or subject2):
        _die(
            "--face 与 --subject/--subject2 互斥：人脸库条目本身就是身份锚，"
            "两个身份来源的图会互相揉脸（要体形锚用 --body-lock）"
        )
    if body_lock_text and not face:
        _die("--body-lock 只在 --face 流程生效（有主体档案时体形锚走档案 body_lock）")
    if not source:
        source = poses_service.SOURCE_ID
    with storage.connect() as conn:
        try:
            action = poses_service.pose_action(conn, pose_id, angle, source)
            row = conn.execute(
                "SELECT line, number, title, file_path, aspect_ratio FROM pose_images WHERE source = ? AND pose_id = ? AND angle = ?",
                (source, action["pose_id"], action["angle"]),
            ).fetchone()
            pose_display = (poses_service.POSE_SOURCES.get(source) or {}).get("display_type", "line")
            # 自建文本库（display_type=text）的无图动作走文本锚：描述即锚，无姿势参考图
            pose_text = row is not None and not str(row["file_path"] or "").strip()
            slot_label = "front"
            slot = None
            if subject:
                line = row["line"] if row is not None else ""
                slot_label, slot = poses_service.subject_slot_for_prompt(conn, subject, line)
            slot2 = storage.get_subject_image(conn, subject2, "front") if subject2 else None
            body_lock: list[str] | None = None
            if subject and costume:
                profile = storage.get_subject(conn, subject)
                body_lock = list(profile.body_lock) if profile else None
            elif face:
                body_lock = [str(x).strip() for x in body_lock_text if str(x).strip()] or None
            face_section: str | None = None
            if face:
                try:
                    f_source, f_id = faces_service.resolve_face(conn, face)
                    face_section = faces_service.item_section(conn, f_id, source=f_source)
                except faces_service.FaceError as exc:
                    _die(str(exc))
            costume_note = ""
            costume_display = "ghost"
            costume_policy: dict | None = None
            c_has_image = True
            if costume:
                try:
                    c_row = costumes_service.resolve_ref(conn, costume)
                    costume_note = costumes_service.note_text(
                        conn, f"{c_row['source_id']}/{c_row['item_id']}"
                    )
                    costume_display = c_row["display_type"]
                    import json as _json

                    costume_policy = (
                        _json.loads(c_row["subject_policy"])
                        if str(c_row["subject_policy"] or "").strip()
                        else None
                    )
                    # 纯文本条目（无图）走文本锚（与网页 compose 同判）
                    c_has_image = bool(
                        str(c_row["file_path"] or "").strip()
                        or str(c_row["image_path"] or "").strip()
                    )
                except costumes_service.CostumeError as exc:
                    _die(str(exc))
        except poses_service.PoseError as exc:
            _die(str(exc))
    if row is None:
        _die("姿势库为空 —— 先跑 scripts/download_pose_db.py，再 charvar pose import")
    if not action["action_text"].strip():
        _die(
            f"该动作视角还没有动作描述：{action['pose_id']} / {action['angle']}\n"
            f"先写：charvar pose action {action['pose_id']} --angle {action['angle']} --set '动作描述'"
        )
    kind = pose_prompt_module.kind_of_line(row["line"])
    if subject2 and kind != "pair":
        _die("--subject2 只对双人（2人絡み）动作有效")
    if pose_text and (subject2 or kind == "pair"):
        _die("双人动作需要姿势参考图（线稿/深度）—— 文本锚只接单人动作")
    costume_file = None
    c_text_only = False
    if costume:
        if kind == "pair":
            _die("--costume 暂不支持双人（2人絡み）动作")
        if not c_has_image:
            # 纯文本条目走文本锚：无服装参考图（refs 里不占槽位）
            c_text_only = True
            try:
                pose_prompt_module.costume_text_mode_ok(c_has_image, costume_policy)
                if not str(costume_note or "").strip():
                    _die(
                        "这条服饰条目没有文本层（prompt_text / keywords 都为空）"
                        "—— 文本锚定没有可锚的内容"
                    )
            except ValueError as exc:
                _die(str(exc))
        else:
            try:
                costume_file = costumes_service.prepared_reference_file(costume)
            except costumes_service.CostumeError as exc:
                _die(str(exc))
    if face and kind == "pair":
        _die("--face 暂不支持双人（2人絡み）动作：双人身份走 --subject/--subject2")
    prompt = pose_prompt_module.build_prompt(
        row["line"],
        action["action_text"],
        pair_two_subjects=bool(subject2),
        costume=bool(costume),
        costume_has_image=not c_text_only,
        pose_has_image=not pose_text,
        body_lock=body_lock,
        costume_keywords=costume_note or None,
        costume_display=costume_display,
        costume_policy=costume_policy,
        pose_display=pose_display,
        face_section=face_section,
    )
    if not json_out:
        typer.echo(prompt)
    if not run:
        return
    pose_file = None
    if not pose_text:
        pose_file = poses_service.prepared_reference_file(
            action["pose_id"], action["angle"], source=source
        )
    refs = []
    if face_section:
        refs.append(faces_service.prepared_reference_file(f_id, source=f_source))
    else:
        if not subject:
            _die("--run 需要 --subject（主体档案 id）或 --face（人脸库身份锚）")
        if slot is None or not slot.get("file_path"):
            _die(f"主体档案没有 {slot_label} 槽位图：{subject}")
        subject_file = paths.data_dir() / str(slot["file_path"])
        if not subject_file.exists():
            _die(f"主体 {slot_label} 槽位图文件缺失：{slot['file_path']}")
        refs.append(subject_file)
    if subject2:
        if slot2 is None or not slot2.get("file_path"):
            _die(f"主体档案没有 front 槽位图：{subject2}")
        subject_file2 = paths.data_dir() / str(slot2["file_path"])
        if not subject_file2.exists():
            _die(f"主体 front 槽位图文件缺失：{slot2['file_path']}")
        refs.append(subject_file2)
    if pose_file is not None:
        refs.append(pose_file)
    if costume_file is not None:
        refs.append(costume_file)
    # 画幅：请求显式 > 该动作声明的默认（自建库 aspect 字段） > 3:4
    if not aspect:
        aspect = str(row["aspect_ratio"] if row is not None else "") or "3:4"
    req = adhoc_service.AdhocRequest(
        prompt=prompt,
        backend=backend,
        negative_prompt=negative,
        reference_paths=refs,
        aspect_ratio=aspect,
        resolution=resolution,
        seed=seed,
        wait=wait,
        out=out,
    )
    _run_adhoc(req, json_out)


@costume_app.command("prompt")
def costume_prompt_cmd(
    item_id: str = typer.Argument(..., help="服饰条目 id，如 SPR-0001"),
    subject: Optional[str] = typer.Option(None, "--subject", help="主体档案 id（--run 必填，取 front 槽位图）"),
    face: Optional[str] = typer.Option(None, "--face", help="人脸库条目 id（支持唯一前缀与 source/id 前缀；face/styling 条目即身份锚，与 --subject 互斥）"),
    body_lock_text: list[str] = typer.Option([], "--body-lock", help="体形锚句（英文短句，可多次；仅 --face 生效）"),
    run: bool = typer.Option(False, "--run", help="拼好的提示词直接出图（adhoc 通路）"),
    backend: str = typer.Option("comfyui", "--backend", help="comfyui / openrouter / dreamina"),
    aspect: str = typer.Option("3:4", "--aspect", help="画幅：3:4/1:1/16:9/…"),
    resolution: str = typer.Option("1k", "--resolution", help="分辨率档：1k/2k（或 OpenRouter 模型枚举）"),
    seed: int = typer.Option(0, "--seed", help="0 = 固定复现；换种子出不同图"),
    negative: Optional[str] = typer.Option(None, "--negative", help="负向提示词（空串 = 明确不用）"),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="另外落一份到这个路径"),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="等待出图完成（默认）"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出（提示词不回显）"),
) -> None:
    """单主体 + 服饰 → 换装全身图提示词（无动作参考）。

    <image1> = 主体档案 front 槽位图（角色锚定），<image2> = 服饰参考图（换装
    锚定，role=costume 语义；catalog 英文关键词拼「服装要点」注记进提示词）。
    纯文本条目（无参考图）走文本锚定 —— 服饰文本整段进提示词，refs 里不占槽位。
    --face <face_id> 时 <image1> = 人脸库条目（face/styling 条目即身份锚，与
    --subject 互斥；体形锚用 --body-lock 手给）。要「主体 + 动作 + 服饰」用
    `charvar pose prompt --costume`。
    """
    from charvar import adhoc as adhoc_service
    from charvar import costumes as costumes_service
    from charvar import faces as faces_service
    from charvar import paths
    from charvar import pose_prompt as pose_prompt_module
    from charvar import poses as poses_service

    if face and subject:
        _die(
            "--face 与 --subject 互斥：人脸库条目本身就是身份锚，"
            "两个身份来源的图会互相揉脸（要体形锚用 --body-lock）"
        )
    if body_lock_text and not face:
        _die("--body-lock 只在 --face 流程生效（有主体档案时体形锚走档案 body_lock）")

    c_has_image = True
    body_lock: list[str] | None = None
    face_section: str | None = None
    slot_label, slot = "front", None
    with storage.connect() as conn:
        try:
            c_row = costumes_service.resolve_ref(conn, item_id)
            keywords = costumes_service.note_text(
                conn, f"{c_row['source_id']}/{c_row['item_id']}"
            )
            display = c_row["display_type"]
            c_has_image = bool(
                str(c_row["file_path"] or "").strip() or str(c_row["image_path"] or "").strip()
            )
            import json as _json

            c_policy = (
                _json.loads(c_row["subject_policy"])
                if str(c_row["subject_policy"] or "").strip()
                else None
            )
        except costumes_service.CostumeError as exc:
            _die(str(exc))
        if face:
            try:
                f_source, f_id = faces_service.resolve_face(conn, face)
                face_section = faces_service.item_section(conn, f_id, source=f_source)
            except faces_service.FaceError as exc:
                _die(str(exc))
            body_lock = [str(x).strip() for x in body_lock_text if str(x).strip()] or None
        elif subject:
            profile = storage.get_subject(conn, subject)
            slot_label, slot = poses_service.subject_slot_for_prompt(conn, subject, "")
            body_lock = list(profile.body_lock) if profile else None
    c_text_only = False
    if not c_has_image:
        # 纯文本条目走文本锚：无服装参考图（refs 里不占槽位）
        c_text_only = True
        try:
            pose_prompt_module.costume_text_mode_ok(c_has_image, c_policy)
            if not str(keywords or "").strip():
                _die(
                    "这条服饰条目没有文本层（prompt_text / keywords 都为空）"
                    "—— 文本锚定没有可锚的内容"
                )
        except ValueError as exc:
            _die(str(exc))
    prompt = pose_prompt_module.build_costume_prompt(
        body_lock=body_lock, costume_keywords=keywords, costume_display=display,
        costume_policy=c_policy,
        face_section=face_section,
        costume_has_image=not c_text_only,
    )
    if not json_out:
        typer.echo(prompt)
    if not run:
        return
    if not face and not subject:
        _die("--run 需要 --subject（主体档案 id）或 --face（人脸库身份锚）")
    if c_has_image:
        try:
            costume_file = costumes_service.prepared_reference_file(item_id)
        except costumes_service.CostumeError as exc:
            _die(str(exc))
    refs = []
    if face:
        refs.append(faces_service.prepared_reference_file(f_id, source=f_source))
    else:
        if slot is None or not slot.get("file_path"):
            _die(f"主体档案没有 {slot_label} 槽位图：{subject}")
        subject_file = paths.data_dir() / str(slot["file_path"])
        if not subject_file.exists():
            _die(f"主体 {slot_label} 槽位图文件缺失：{slot['file_path']}")
        refs.append(subject_file)
    refs.append(costume_file)
    req = adhoc_service.AdhocRequest(
        prompt=prompt,
        backend=backend,
        negative_prompt=negative,
        reference_paths=refs,
        aspect_ratio=aspect,
        resolution=resolution,
        seed=seed,
        wait=wait,
        out=out,
    )
    _run_adhoc(req, json_out)


@costume_app.command("import")
def costume_import_cmd(source: str = typer.Argument(None, help="库 id（缺省 costume-db-01；动漫库 costume-anime-db-01）")) -> None:
    """磁盘 catalog.json + display_types.json 侧车 → costume_items 索引（幂等重灌）。

    costume_prompts（用户文本层）绝不碰 —— pose_actions 同红线。缺图/魔数不符整批拒绝。
    """
    from charvar import costumes as costumes_service
    from charvar import storage

    source_id = str(source or "").strip() or costumes_service.SOURCE_ID
    with storage.connect() as conn:
        try:
            data = costumes_service.import_catalog(conn, source_id)
        except costumes_service.CostumeError as exc:
            _die(str(exc))
    typer.echo(f"导入完成：{data['items']} 条 → costume_items（{data['source_id']}）")


@costume_app.command("import-studio")
def costume_import_studio_cmd() -> None:
    """presets/costumes/<自建库>/ 镜像逐条 → 自建服饰行（平铺库 studio / 人台库 studio-mannequin）。

    DB 是运行时真源，镜像只是重建快照：已存在整条跳过（不覆盖 DB 里改过的文本），
    缺行按镜像补齐（sort_order 家族次序在内）。镜像由 charvar costume export 维护。
    """
    from charvar import costumes as costumes_service
    from charvar import storage

    with storage.connect() as conn:
        try:
            data = costumes_service.import_studio_yaml(conn)
        except costumes_service.CostumeError as exc:
            _die(str(exc))
    typer.echo(f"自建条目：新增 {data['added']}，跳过（已存在）{data['skipped']}")


@costume_app.command("prompt-text")
def costume_prompt_text_cmd(
    ref: str = typer.Argument(..., help="条目引用（SPR-0001 或 costume-db-01/SPR-0001）"),
    set_text: Optional[str] = typer.Option(None, "--set", help="写入文本层（空串 = 清掉该条文本）"),
    json_out: bool = typer.Option(False, "--json", help="当前文本层以 JSON 输出"),
) -> None:
    """读/写一条服饰的文生图提示词（costume_prompts 表；source=manual）。"""
    from charvar import costumes as costumes_service
    from charvar import storage

    with storage.connect() as conn:
        try:
            row = costumes_service.resolve_ref(conn, ref)
        except costumes_service.CostumeError as exc:
            _die(str(exc))
        source_id, item_id = row["source_id"], row["item_id"]
        if set_text is None:
            data = costumes_service.get_costume_prompt(conn, source_id, item_id)
            typer.echo(json.dumps(data, ensure_ascii=False, indent=2) if json_out else data["prompt_text"])
            return
        data = costumes_service.set_costume_prompt(conn, source_id, item_id, set_text)
    typer.echo(
        f"已更新 costume_prompts：{source_id}/{item_id}"
        f"（{len(data['prompt_text'])} 字符，source={data['prompt_source']}）"
    )


@costume_app.command("describe")
def costume_describe_cmd(
    refs: list[str] = typer.Argument(None, help="条目引用（可多个；source/item 或裸 item）"),
    limit: int = typer.Option(0, "--limit", help="本次最多处理几个（0 = 全部给出的）"),
    model: Optional[str] = typer.Option(None, "--model", help="视觉模型（缺省 = 设置页/env 的 LLM 配置）"),
    dry_run: bool = typer.Option(False, "--dry-run", help="只起稿打印，不落库"),
    overwrite: bool = typer.Option(False, "--overwrite", help="已有文本也重写"),
) -> None:
    """LLM 看图起稿服饰条目的 t2i 提示词（落 costume_prompts，source=ai_draft）。

    幂等：已有文本的条目跳过；--overwrite 重写。LLM 需支持视觉。
    """
    from charvar import costume_describe
    from charvar import storage

    if not refs:
        _die("给出至少一个条目引用（如 SPR-0001）")
    picks = list(refs)
    if limit and limit < len(picks):
        picks = picks[:limit]
    with storage.connect() as conn:
        for ref in picks:
            try:
                data = costume_describe.describe_one(
                    conn, ref, model=model, dry_run=dry_run, overwrite=overwrite
                )
            except Exception as exc:  # noqa: BLE001 - 单条失败不拦批次
                typer.echo(f"[{ref}] 起稿失败：{type(exc).__name__}: {exc}")
                continue
            line = f"[{data['ref']}] {data['status']}"
            if data.get("text"):
                line += f"：{data['text'][:120]}"
            typer.echo(line)


@costume_app.command("convert")
def costume_convert_cmd(
    source_file: Optional[str] = typer.Argument(
        None,
        help="服装提示词来源：extract 卡片 JSON / 纯文本提示词（.txt/.md）；缺省或 - 读 stdin",
    ),
    display: str = typer.Option(
        "", "--display",
        help="目标展示形态：ghost=幽灵（隐形模特）/ flat_lay=平铺 / mannequin=假人台",
    ),
    image: Optional[list[str]] = typer.Option(
        None, "--image",
        help="服装原图路径（必填，可重复 ≤4）：原图是视觉事实；需视觉模型，当前模型不支持视觉时用 --model 指定",
    ),
    model: Optional[str] = typer.Option(
        None, "--model", help="LLM 模型覆盖（用 --image 而当前模型不支持视觉时换成视觉模型）",
    ),
    out: Optional[Path] = typer.Option(None, "--out", help="把提示词写入文件（缺省打印到 stdout）"),
    json_out: bool = typer.Option(False, "--json", help="JSON 输出（prompt/display/warnings/image_used/image_count）"),
) -> None:
    """服装原图 + 该图提示词 → 幽灵/平铺/人台制图提示词（只出提示词，不出图，不落 DB/runs）。

    把已有服装图及其文生图提示词转化成目标展示形态的制图提示词
    （costume_prompts.ref_prompt 口径，英文单段 t2i prompt）：
    ghost=隐形模特（幽灵图）/ flat_lay=平铺俯拍 / mannequin=假人台。
    原图是视觉事实（件数/款式/配色/材质/图案/配件），提示词补充细节，冲突以原图为准。
    默认 stdout 只输出提示词本身（可管道接 charvar image），说明与警告写 stderr。
    """
    from charvar import costume_convert
    from charvar import llm as llm_service
    from charvar import settings_service

    if display not in costume_convert.DISPLAY_CHOICES:
        _die(
            "--display 必填："
            f"{'/'.join(costume_convert.DISPLAY_CHOICES)}"
            f"（收到：{display or '空'}）"
        )
    images = list(image or [])
    if not images:
        _die("要转化的服装原图：至少给一张 --image <服装图>")
    if len(images) > costume_convert.MAX_IMAGES:
        _die(f"--image 最多 {costume_convert.MAX_IMAGES} 张")

    if source_file not in (None, "-"):
        src_path = Path(source_file)
        if not src_path.is_file():
            _die(f"来源文件不存在：{src_path}")
        try:
            raw_text = src_path.read_text(encoding="utf-8")
        except OSError as exc:
            _die(f"无法读取来源文件 {src_path}：{exc}")
    elif sys.stdin.isatty():
        _die("要转化的服装提示词：传文件路径或从 stdin 喂入（charvar costume convert <提示词文件> --display ghost --image <服装图>）")
    else:
        raw_text = sys.stdin.read()
    try:
        source = costume_convert.parse_source(raw_text)
    except ValueError as exc:
        _die(str(exc))

    data_urls: list[str] = []
    for item in images:
        img_path = Path(item)
        if not img_path.is_file():
            _die(f"服装原图不存在：{img_path}")
        try:
            data_urls.append(costume_convert.image_data_url(img_path))
        except Exception as exc:  # noqa: BLE001 - 图片损坏要友好报错
            _die(f"服装原图无法读取（{img_path}）：{exc}")

    with storage.connect() as conn:
        config = settings_service.llm_overrides(conn)
    try:
        result = costume_convert.generate_costume_prompt(
            source=source,
            display=display,
            image_data_urls=data_urls,
            model=model,
            config=config,
        )
    except llm_service.LLMError as exc:
        _die(f"LLM 调用失败：{exc}（--image 需要视觉模型：可用 --model 指定支持视觉的模型）")
    except ValueError as exc:
        _die(f"转化结果不合格：{exc}")

    if json_out:
        typer.echo(json.dumps(result, ensure_ascii=False, indent=2))
        return

    notes = costume_convert.format_notes(result)
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(result["prompt"] + "\n", encoding="utf-8")
        typer.secho(f"已写入 → {out}", fg=typer.colors.GREEN, err=True)
        typer.secho(notes, err=True)
        return
    typer.secho(notes, err=True)
    typer.echo(result["prompt"])


@costume_app.command("export")
def costume_export_cmd(
    ref: str = typer.Argument(..., help="条目引用（source/item 或裸 item）"),
    out: Optional[Path] = typer.Option(None, "--out", help="输出目录（缺省 presets/costumes/<source_id>/）"),
) -> None:
    """单条服饰（含文本层）快照回 presets/costumes/<source_id>/<item_id>.yaml。"""
    from charvar import costumes as costumes_service
    from charvar import storage

    with storage.connect() as conn:
        try:
            path = costumes_service.export_item(conn, ref, out)
        except costumes_service.CostumeError as exc:
            _die(str(exc))
    typer.echo(f"已导出：{path}")


@pose_app.command("describe")
def pose_describe_cmd(
    angle: str = typer.Option("正面", "--angle", help="视角（原文）"),
    pose_id: list[str] = typer.Option([], "--pose-id", help="只处理指定动作（可重复）"),
    limit: int = typer.Option(0, "--limit", help="本次最多处理几个（0 = 全部缺描述的）"),
    model: Optional[str] = typer.Option(None, "--model", help="视觉模型（缺省 = 设置页/env 的 LLM 配置）"),
    dry_run: bool = typer.Option(False, "--dry-run", help="只起稿打印，不落库"),
    overwrite: bool = typer.Option(False, "--overwrite", help="已有描述也重写（source 记 ai_draft）"),
    source: str = typer.Option("", "--source", help="库 id（缺省 pose-db-01）"),
    json_out: bool = typer.Option(False, "--json", help="汇总以 JSON 输出"),
) -> None:
    """调用项目 LLM 看缩略图批量起稿动作描述（写入 source=ai_draft）。

    方法与样板见 docs/姿势库.md「动作描述怎么写」；已写的自动跳过，
    失败的（校验不过/视觉不支持）重跑一遍续传。模型无视觉时用 --model 换。
    """
    from charvar import pose_describe

    with storage.connect() as conn:
        if pose_id:
            results = []
            for pid in pose_id:
                r = pose_describe.describe_one(
                    conn, pid, angle, model=model, dry_run=dry_run, overwrite=overwrite, source=source
                )
                head = (r.get("text") or r.get("error") or "")[:40]
                typer.echo(f"[{r['status']:>7}] {pid} · {angle} | {head}")
                results.append(r)
            summary = {
                "angle": angle,
                "done": sum(1 for r in results if r["status"] == "done"),
                "skipped": sum(1 for r in results if r["status"] == "skipped"),
                "draft": sum(1 for r in results if r["status"] == "draft"),
                "errors": sum(1 for r in results if r["status"] == "error"),
                "results": results,
            }
        else:
            try:
                summary = pose_describe.describe_batch(
                    conn, angle=angle, limit=limit, model=model, dry_run=dry_run, overwrite=overwrite, source=source
                )
            except Exception as exc:  # noqa: BLE001 - key/网络统一转友好提示
                _die(f"{type(exc).__name__}: {exc}")
    typer.echo(
        f"汇总：{summary['angle']}  完成 {summary['done']} · 跳过 {summary['skipped']}"
        f" · 试稿 {summary['draft']} · 失败 {summary['errors']}"
    )
    if json_out:
        typer.echo(json.dumps({k: v for k, v in summary.items() if k != "results"}, ensure_ascii=False))


# ---------- face（人脸库） ----------

@face_app.command("import")
def face_import_cmd(
    source: str = typer.Argument("", help="下载目录（缺省 data/faces/face-db-01/；目录名必须是登记的库 id）"),
) -> None:
    """把磁盘下载目录灌进 face_items 表（幂等；先跑 scripts/download_face_db.py --source <库id>）。

    库 id 取目录名（data/faces/face-db-01 → face-db-01），必须已在
    faces.FACE_SOURCES 登记过。
    """
    from charvar import faces as faces_service

    directory = Path(source) if source else None
    source_id = directory.name if directory else faces_service.SOURCE_ID
    if source and source_id not in faces_service.FACE_SOURCES:
        _die(
            f"没有登记这个人脸库：{source_id}（known={'/'.join(faces_service.FACE_SOURCES)}；"
            "先在 charvar/faces.py 的 FACE_SOURCES 加一行）"
        )
    try:
        info = faces_service.import_catalog(storage.connect(), source_id, directory)
    except faces_service.FaceError as exc:
        _die(str(exc))
    typer.echo(f"人脸库已导入：{info['faces']} 条（source={info['source']}）")


@face_app.command("list")
def face_list_cmd(
    source: str = typer.Option("", "--source", help="按库 id 过滤（face-db-01/…）"),
    section: str = typer.Option("", "--section", help="按形态过滤（face/styling）"),
    hair: str = typer.Option("", "--hair", help="按发型类别原文过滤"),
    media: str = typer.Option("", "--media", help="按 media_type 过滤（real=真人/anime=动漫）"),
    query: str = typer.Option("", "--q", "--query", help="按 style/hair/id 过滤"),
    json_out: bool = typer.Option(False, "--json", help="以 JSON 输出"),
) -> None:
    """浏览人脸库（多库全量清单）。"""
    from charvar import faces as faces_service

    with storage.connect() as conn:
        try:
            if source:
                faces_service._source_or_raise(source)
            data = faces_service.list_faces(
                conn, source=source, section=section, hair=hair, media=media, q=query
            )
        except faces_service.FaceError as exc:
            _die(str(exc))
    if json_out:
        typer.echo(json.dumps(data, ensure_ascii=False, indent=1))
        return
    items = data["items"]
    if not items:
        _die("人脸库为空 —— 先跑 scripts/download_face_db.py，再 charvar face import")
    src_list = " / ".join(s["id"] + f"（{s['zh']}）" for s in data["sources"])
    typer.echo(f"共 {len(items)} 条（sources={src_list}；--source <id> 可单库过滤）")
    for it in items:
        typer.echo(
            f"[{it['source']}]\t{it['face_id']}\t[{it['section']} · {it['hair'] or '-'}] {it['style']}"
        )


# ---------- 服饰条目编辑（policy / keywords / 收藏 / 制图提示词 / 重生成） ----------

def _costume_sync_mirror(conn: object, source_id: str, item_id: str) -> None:
    """自建条目编辑后自动同步镜像 yaml（站点条目无镜像 —— DB 就是它的真源）。"""
    from charvar import costumes as costumes_service

    if source_id in costumes_service.STUDIO_SOURCE_IDS:
        costumes_service.export_item(conn, f"{source_id}/{item_id}")


def _costume_target(conn: object, ref: str) -> tuple:
    """条目 ref → (source_id, item_id)；查不到直接退出。"""
    from charvar import costumes as costumes_service

    try:
        row = costumes_service.item_row(conn, ref)
    except costumes_service.CostumeError as exc:
        _die(str(exc))
    return str(row["source_id"]), str(row["item_id"])


@costume_app.command("policy")
def costume_policy_cmd(
    ref: str = typer.Argument(..., help="服饰条目 ref（如 SPR-0001 或 studio/…）"),
    clothing: str = typer.Option("", "--clothing", help="replace（整套替换）/ keep（保留衣物） / add（叠加袜类）"),
    accessories: str = typer.Option("", "--accessories", help="remove（摘鞋袜配件）/ keep"),
) -> None:
    """看 / 写条目的换装策略（叠加型 clothing=add：保留原衣着、换/加袜类）。

    策略存 costume_items.subject_policy —— catalog 重灌不碰该列，编辑是持久的；
    studio 条目写完自动同步镜像 yaml。不带 --clothing/--accessories 时只显示当前策略。
    """
    import json as _json

    from charvar import costumes as costumes_service
    from charvar import storage

    with storage.connect() as conn:
        source_id, item_id = _costume_target(conn, ref)
        row = costumes_service.item_row(conn, f"{source_id}/{item_id}")
        current = _json.loads(row["subject_policy"]) if str(row["subject_policy"] or "").strip() else {}
        if not clothing and not accessories:
            typer.echo(_json.dumps(current, ensure_ascii=False))
            return
        policy = dict(current)
        if clothing:
            policy["clothing"] = clothing
        if accessories:
            policy["accessories"] = accessories
        try:
            normalized = costumes_service.set_item_policy(conn, source_id, item_id, policy)
        except (costumes_service.CostumeError, ValueError) as exc:
            _die(f"策略不合法：{exc}")
        _costume_sync_mirror(conn, source_id, item_id)
    typer.echo(
        f"策略已更新：{source_id}/{item_id} → {_json.dumps(normalized, ensure_ascii=False)}"
    )


@costume_app.command("favorite")
def costume_favorite_cmd(
    ref: str = typer.Argument(..., help="服饰条目 ref"),
    favorite: bool = typer.Option(None, "--on/--off", help="--on 收藏 / --off 取消；都不给 = 切换"),
) -> None:
    """收藏 / 取消收藏（独立用户层表 costume_favorites，catalog 重灌不碰）。"""
    from charvar import costumes as costumes_service
    from charvar import storage

    with storage.connect() as conn:
        source_id, item_id = _costume_target(conn, ref)
        try:
            result = costumes_service.toggle_favorite(
                conn, source_id, item_id,
                favorite=None if favorite is None else bool(favorite),
            )
        except costumes_service.CostumeError as exc:
            _die(str(exc))
    if result["favorite"]:
        typer.echo(f"已收藏：{result['source_id']}/{result['item_id']}")
    else:
        typer.echo(f"已取消收藏：{result['source_id']}/{result['item_id']}")


@costume_app.command("keywords")
def costume_keywords_cmd(
    ref: str = typer.Argument(..., help="服饰条目 ref（关键词编辑只对自建条目开放）"),
    set_value: str = typer.Option(None, "--set", help="新的关键词清单（英文部件短清单；空串 = 清掉；缺省 = 只看）"),
) -> None:
    """看 / 写自建条目的关键词（部件短清单：卡片预览 / 检索 / 「服装要点」注记回退）。

    站点条目的关键词逐字来自 catalog.json（站点数据红线），拒绝修改。
    """
    from charvar import costumes as costumes_service
    from charvar import storage

    with storage.connect() as conn:
        source_id, item_id = _costume_target(conn, ref)
        if set_value is None:
            row = costumes_service.item_row(conn, f"{source_id}/{item_id}")
            typer.echo(row["keywords"])
            return
        try:
            result = costumes_service.set_keywords(conn, source_id, item_id, set_value)
        except costumes_service.CostumeError as exc:
            _die(str(exc))
        _costume_sync_mirror(conn, source_id, item_id)
    typer.echo(f"关键词已更新：{result['source_id']}/{result['item_id']}")


@costume_app.command("ref-prompt")
def costume_ref_prompt_cmd(
    ref: str = typer.Argument(..., help="服饰条目 ref"),
    set_value: str = typer.Option(None, "--set", help="新的平铺制图提示词（空串 = 清掉；缺省 = 只看）"),
) -> None:
    """看 / 写平铺制图提示词（ref_prompt，参考图重生成的原料；与服饰段 prompt_text 分层）。

    没有制图提示词的条目不能重生成参考图（`charvar costume regen` 会拒绝）。
    """
    from charvar import costumes as costumes_service
    from charvar import storage

    with storage.connect() as conn:
        source_id, item_id = _costume_target(conn, ref)
        if set_value is None:
            prompt = costumes_service.get_costume_prompt(conn, source_id, item_id)
            typer.echo(prompt["ref_prompt"])
            return
        try:
            result = costumes_service.set_ref_prompt(conn, source_id, item_id, set_value)
        except costumes_service.CostumeError as exc:
            _die(str(exc))
        _costume_sync_mirror(conn, source_id, item_id)
    typer.echo(
        f"制图提示词已更新（长度 {len(result['ref_prompt'])}）：{result['source_id']}/{result['item_id']}"
    )


@costume_app.command("regen")
def costume_regen_cmd(
    ref: str = typer.Argument(..., help="自建服饰条目 ref（如 studio/stockings_8_sheer_black_15d）"),
    seed: int = typer.Option(None, "--seed", help="缺省 = 条目固定种子（同提示词可复现）；换种子重摇"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出"),
) -> None:
    """按 ref_prompt 重新生成参考图（ComfyUI 2k 3:4；三档回写 + 旧稿备份 + 镜像同步）。

    前提：自建条目 + 已写平铺制图提示词（没有提示词不能重生成）。
    """
    from charvar import costumes as costumes_service
    from charvar import storage

    with storage.connect() as conn:
        source_id, item_id = _costume_target(conn, ref)
    try:
        result = costumes_service.regenerate_reference(source_id, item_id, seed=seed)
    except costumes_service.CostumeError as exc:
        _die(str(exc))
    if json_out:
        typer.echo(json.dumps(result, ensure_ascii=False))
        return
    typer.echo(
        f"参考图已重生成：{result['source_id']}/{result['item_id']}"
        f"（seed {result['seed']}，{result['width']}×{result['height']}）"
    )

# ---------- 知识库 ----------

def _fmt_item_brief(item: dict) -> str:
    tags = "、" + "、".join(item["tags"]) if item["tags"] else ""
    state = "已整理" if item["content"] else "只存原文"
    return f"{item['id']}｜{item['title']}｜{state}｜{item['source_type']}{tags}"


@knowledge_app.command("add")
def knowledge_add(
    source_url: Optional[str] = typer.Argument(None, help="X 帖子或 GitHub 链接（自动抓取）；不传则用 --raw-file/--text 手动保存"),
    raw_file: Optional[str] = typer.Option(None, "--raw-file", help="原文文件（- 表示 stdin）；手动保存外部网页内容用这个"),
    text: Optional[str] = typer.Option(None, "--text", help="原文直接给一段文本"),
    title: Optional[str] = typer.Option(None, "--title", help="标题（缺省按抓取结果/自动生成）"),
    tags: str = typer.Option("", "--tags", help="标签，逗号分隔"),
    digest: bool = typer.Option(False, "--digest", help="保存后立即调 LLM 整理（写 content）"),
    item_id: Optional[str] = typer.Option(None, "--id", help="词条 id（缺省从标题生成 slug）"),
    overwrite: bool = typer.Option(False, "--overwrite", "-f", help="同 id 覆盖"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出（外部 agent）"),
) -> None:
    """存一条知识词条：URL 自动抓（X / GitHub），或 --raw-file/--text 手动存。"""
    from charvar import knowledge as knowledge_service
    from charvar import settings_service

    raw = ""
    if raw_file:
        raw = sys.stdin.read() if raw_file == "-" else Path(raw_file).read_text(encoding="utf-8")
    elif text:
        raw = text
    fetched: dict = {}
    if source_url:
        try:
            fetched = knowledge_service.fetch_source(source_url)
        except knowledge_service.KnowledgeError as exc:
            _die(str(exc))
        raw = fetched["raw"]
        if not title and fetched.get("title"):
            title = fetched["title"]
    if not raw.strip():
        _die("没有原文：给 URL 自动抓，或 --raw-file / --text 手动给内容")

    conn = storage.connect()
    try:
        item = knowledge_service.add_item(
            conn,
            title=title or "",
            raw=raw,
            source_type=fetched.get("source_type") or "manual",
            source_url=fetched.get("source_url") or (source_url or ""),
            author=fetched.get("author") or "",
            tags=tags,
            captured_at=fetched.get("captured_at") or "",
            item_id=item_id or "",
            overwrite=overwrite,
        )
        if digest:
            with storage.connect() as cfg_conn:
                config = settings_service.llm_overrides(cfg_conn)
            try:
                result = knowledge_service.generate_digest(title=item["title"], raw=item["raw"], config=config)
            except Exception as exc:  # LLMError / LLMParseError / ValueError
                _die(f"已存原文（id={item['id']}），但整理失败：{exc}")
            item = knowledge_service.update_item(
                conn,
                item["id"],
                title=result["title"] or title or "",
                tags=result["tags"] or item["tags"] or tags,
                content=result["content"],
                content_source="ai",
            )
        result_item = item
    finally:
        conn.close()
    if json_out:
        typer.echo(json.dumps(result_item, ensure_ascii=False))
        return
    typer.echo(f"已存词条：{_fmt_item_brief(result_item)}")
    if result_item.get("source_url"):
        typer.echo(f"  来源：{result_item['source_url']}")
    if not result_item["content"]:
        typer.secho("  未整理：跑 charvar knowledge digest <id> 生成笔记", fg=typer.colors.YELLOW)


@knowledge_app.command("list")
def knowledge_list(
    q: str = typer.Option("", "--q", help="关键词（LIKE 全文过滤）"),
    tag: str = typer.Option("", "--tag", help="标签过滤，逗号分隔（AND）"),
    source_type: str = typer.Option("", "--source", help="来源过滤：x/github/web/manual"),
    limit: int = typer.Option(200, "--limit", help="最多返回条数"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出（外部 agent）"),
) -> None:
    from charvar import knowledge as knowledge_service

    with storage.connect() as conn:
        items = knowledge_service.list_items(conn, q=q, tag=tag, source_type=source_type, limit=limit)
    if json_out:
        typer.echo(json.dumps(items, ensure_ascii=False))
        return
    if not items:
        typer.echo("（没有词条）")
        return
    for item in items:
        typer.echo(_fmt_item_brief(item))


@knowledge_app.command("show")
def knowledge_show(
    item_id: str = typer.Argument(..., help="词条 id"),
    raw: bool = typer.Option(False, "--raw", help="只看原文（缺省看整理笔记）"),
) -> None:
    from charvar import knowledge as knowledge_service

    with storage.connect() as conn:
        item = knowledge_service.get_item(conn, item_id)
    if item is None:
        _die(f"词条不存在：{item_id}")
    typer.echo(f"id: {item['id']}")
    typer.echo(f"title: {item['title']}")
    typer.echo(f"tags: {','.join(item['tags'])}")
    typer.echo(f"source: {item['source_type']} {item['source_url']}（作者 {item['author'] or '未知'}）")
    typer.echo(f"状态: {'已整理' if item['content'] else '只存原文'}（raw {len(item['raw'])} 字符）")
    typer.echo("---")
    typer.echo(item["raw"] if raw else (item["content"] or "（还没有整理笔记）"))


@knowledge_app.command("edit")
def knowledge_edit(
    item_id: str = typer.Argument(..., help="词条 id"),
    title: Optional[str] = typer.Option(None, "--title", help="新标题"),
    tags: Optional[str] = typer.Option(None, "--tags", help="新标签（逗号分隔；替换全部）"),
    raw_file: Optional[str] = typer.Option(None, "--raw-file", help="用文件内容替换原文（- 表示 stdin）"),
    content_file: Optional[str] = typer.Option(None, "--content-file", help="用文件内容替换整理笔记（- 表示 stdin）"),
) -> None:
    """手动改词条（不传的参数不动；原文/笔记用文件替换是刻意的——终端里贴长 Markdown 不友好）。"""
    from charvar import knowledge as knowledge_service

    updates: dict = {}
    if raw_file is not None:
        updates["raw"] = sys.stdin.read() if raw_file == "-" else Path(raw_file).read_text(encoding="utf-8")
    if content_file is not None:
        updates["content"] = sys.stdin.read() if content_file == "-" else Path(content_file).read_text(encoding="utf-8")
        updates["content_source"] = "manual"
    with storage.connect() as conn:
        item = knowledge_service.update_item(
            conn, item_id, title=title, tags=tags, content_source="manual", **updates
        )
    if item is None:
        _die(f"词条不存在：{item_id}")
    typer.echo(f"已更新：{_fmt_item_brief(item)}")


@knowledge_app.command("digest")
def knowledge_digest(
    item_id: str = typer.Argument(..., help="词条 id"),
    json_out: bool = typer.Option(False, "--json", help="结果以 JSON 输出（外部 agent）"),
) -> None:
    """用 LLM 把原文整理成结构化笔记（重跑会覆盖现有整理,原文不动）。"""
    from charvar import knowledge as knowledge_service
    from charvar import settings_service

    with storage.connect() as conn:
        item = knowledge_service.get_item(conn, item_id)
        if item is None:
            _die(f"词条不存在：{item_id}")
        if not item["raw"]:
            _die("该词条没有原文，无法整理（先补 raw：charvar knowledge edit）")
        config = settings_service.llm_overrides(conn)
    try:
        result = knowledge_service.generate_digest(title=item["title"], raw=item["raw"], config=config)
    except Exception as exc:
        _die(f"整理失败：{exc}")
    with storage.connect() as conn:
        item = knowledge_service.update_item(
            conn,
            item_id,
            title=result["title"],
            tags=result["tags"],
            content=result["content"],
            content_source="ai",
        )
    if json_out:
        assert item is not None
        typer.echo(json.dumps(item, ensure_ascii=False))
        return
    assert item is not None
    typer.echo(f"已整理：{_fmt_item_brief(item)}")
    typer.echo("---")
    typer.echo(item["content"])


@knowledge_app.command("delete")
def knowledge_delete(
    item_id: str = typer.Argument(..., help="词条 id"),
) -> None:
    """删除词条（原文与笔记一起去，不可恢复）。"""
    from charvar import knowledge as knowledge_service

    with storage.connect() as conn:
        deleted = knowledge_service.delete_item(conn, item_id)
    if not deleted:
        _die(f"词条不存在：{item_id}")
    typer.echo(f"已删除：{item_id}")


def main() -> None:
    """console script 入口（pyproject.toml 声明 charvar.cli:main）。"""
    app()


if __name__ == "__main__":
    main()
