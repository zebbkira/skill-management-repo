"""Skill 注册中心 - 管理中心仓库中的 skill"""

from __future__ import annotations

import re
import shutil
from datetime import date
from pathlib import Path

import yaml

from skillmgr.config import SKILLS_DIR
from skillmgr.file_rules import (
    collect_preserve_patterns,
    compute_dir_fingerprint,
    is_ignored_part,
    is_private_env_name,
    iter_managed_files,
)
from skillmgr.models import Skill, SkillMeta


def _import_ignore(directory: str, names: list[str]) -> set[str]:
    """导入整目录时剔除 .git / __pycache__ / *.pyc 等噪音文件与私有 .env 文件。"""
    del directory
    ignored: set[str] = set()
    for name in names:
        if is_ignored_part(name) or is_private_env_name(name):
            ignored.add(name)
    return ignored


def _skill_dir(skill_name: str) -> Path:
    return SKILLS_DIR / skill_name


def _meta_path(skill_name: str) -> Path:
    return _skill_dir(skill_name) / "skill.yaml"


def _content_path(skill_name: str) -> Path:
    return _skill_dir(skill_name) / "skill.md"


def skill_exists(skill_name: str) -> bool:
    """检查 skill 是否存在"""
    return _meta_path(skill_name).exists()


def load_skill_meta(skill_name: str) -> SkillMeta | None:
    """加载 skill 元数据"""
    meta_file = _meta_path(skill_name)
    if not meta_file.exists():
        return None
    try:
        with open(meta_file, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        # 确保 description 不为 None
        if data.get("description") is None:
            data["description"] = skill_name
        return SkillMeta(**data)
    except Exception:
        return None


def load_skill(skill_name: str) -> Skill | None:
    """加载完整的 skill（元数据 + 内容）"""
    meta = load_skill_meta(skill_name)
    if meta is None:
        return None
    skill_dir = _skill_dir(skill_name)
    content_file = _find_skill_md(skill_dir)
    content = ""
    if content_file is not None and content_file.exists():
        content = content_file.read_text(encoding="utf-8")
    source_dir = str(skill_dir.resolve())
    return Skill(meta=meta, content=content, source_dir=source_dir)


def save_skill(skill: Skill) -> None:
    """保存 skill 到中心仓库"""
    skill_dir = _skill_dir(skill.meta.name)
    skill_dir.mkdir(parents=True, exist_ok=True)

    # 保存元数据（preserve/source 为空时不额外写入，保持既有 skill.yaml 整洁）
    meta_data = skill.meta.model_dump()
    if not meta_data.get("preserve"):
        meta_data.pop("preserve", None)
    if skill.meta.source is None:
        meta_data.pop("source", None)
    else:
        meta_data["source"] = skill.meta.source.compact_dump()
    with open(_meta_path(skill.meta.name), "w", encoding="utf-8") as f:
        yaml.dump(meta_data, f, default_flow_style=False, allow_unicode=True, sort_keys=False)

    # 保存内容：优先保留既有大小写文件名（SKILL.md / skill.md）
    existing_md = _find_skill_md(skill_dir)
    target_md = existing_md if existing_md is not None else (skill_dir / "SKILL.md")
    target_md.write_text(skill.content, encoding="utf-8")


def add_skill(
    name: str,
    description: str = "",
    content: str = "",
    tags: list[str] | None = None,
    category: str = "",
) -> Skill:
    """添加新 skill"""
    if skill_exists(name):
        raise ValueError(f"Skill '{name}' 已存在，请使用 update_skill")

    meta = SkillMeta(
        name=name,
        description=description,
        category=category,
        tags=tags or [],
    )
    skill = Skill(meta=meta, content=content)
    save_skill(skill)
    return skill


def update_skill(
    name: str,
    description: str | None = None,
    content: str | None = None,
    tags: list[str] | None = None,
    version: str | None = None,
    category: str | None = None,
) -> Skill:
    """更新已有 skill"""
    skill = load_skill(name)
    if skill is None:
        raise ValueError(f"Skill '{name}' 不存在")

    if description is not None:
        skill.meta.description = description
    if content is not None:
        skill.content = content
    if tags is not None:
        skill.meta.tags = tags
    if version is not None:
        skill.meta.version = version
    if category is not None:
        skill.meta.category = category

    skill.meta.updated = date.today().isoformat()
    save_skill(skill)
    return skill


def _safe_rmtree(path: Path) -> None:
    """Windows 兼容的安全目录删除（处理只读文件与软链/Junction）。"""
    import os
    import stat
    from skillmgr.file_rules import is_link_or_junction

    if is_link_or_junction(path):
        if path.is_symlink():
            path.unlink()
        else:
            os.rmdir(path)
        return

    def _handle_readonly(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            pass

    try:
        shutil.rmtree(path, onexc=_handle_readonly)
    except TypeError:
        shutil.rmtree(path, onerror=_handle_readonly)


def remove_skill(name: str) -> bool:
    """从中心仓库安全删除指定 skill 目录（防路径穿越）。"""
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise ValueError(f"非法 skill 名称: {name!r}")
    root = SKILLS_DIR.resolve()
    skill_dir = (_skill_dir(name)).resolve()
    if skill_dir.parent != root:
        raise ValueError(f"非法 skill 路径: {name!r}")
    if not skill_dir.exists():
        return False
    _safe_rmtree(skill_dir)
    return True


def list_skills() -> list[SkillMeta]:
    """列出所有 skill 的元数据（懒加载自动补全缺失的 skill.yaml）"""
    if not SKILLS_DIR.exists():
        return []
    results = []
    for d in sorted(SKILLS_DIR.iterdir()):
        if not d.is_dir():
            continue
        # 懒加载：缺失 skill.yaml 时自动生成
        ensure_skill_yaml(d)
        if (d / "skill.yaml").exists():
            meta = load_skill_meta(d.name)
            if meta:
                results.append(meta)
    return results


# ------------------------------------------------------------------
# skill.yaml 自动补全
# ------------------------------------------------------------------

def _find_skill_md(skill_dir: Path) -> Path | None:
    """查找 skill_dir 下的 SKILL.md / skill.md"""
    for fname in ("SKILL.md", "skill.md"):
        p = skill_dir / fname
        if p.exists():
            return p
    return None


def _parse_frontmatter(content: str) -> dict:
    """从 markdown 内容中提取 YAML frontmatter（--- 包裹）"""
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", content, re.DOTALL)
    if not m:
        return {}
    try:
        data = yaml.safe_load(m.group(1)) or {}
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def ensure_skill_yaml(skill_dir: Path) -> bool:
    """确保 skill_dir 下有 skill.yaml，缺失时从 SKILL.md frontmatter 或目录名生成。

    Returns:
        True: 新创建了 skill.yaml
        False: 已存在或无法生成（例如找不到 SKILL.md）
    """
    if not skill_dir.is_dir():
        return False
    yaml_path = skill_dir / "skill.yaml"
    if yaml_path.exists():
        return False

    md_path = _find_skill_md(skill_dir)
    name = skill_dir.name
    description = ""
    tags: list[str] = []
    version = "1.0.0"
    category = ""

    if md_path is not None:
        content = md_path.read_text(encoding="utf-8", errors="ignore")
        fm = _parse_frontmatter(content)
        # frontmatter 优先
        fm_desc = fm.get("description")
        if isinstance(fm_desc, str) and fm_desc.strip():
            description = fm_desc.strip()
        else:
            description = _extract_description(content)
        fm_tags = fm.get("tags")
        if isinstance(fm_tags, list):
            tags = [str(t) for t in fm_tags]
        fm_version = fm.get("version")
        if isinstance(fm_version, (str, int, float)):
            version = str(fm_version)
        fm_category = fm.get("category")
        if isinstance(fm_category, str) and fm_category.strip():
            category = fm_category.strip()

    if not description:
        description = name

    # 强制 name = 目录名，避免 deploy/load 错位
    meta_data = {
        "name": name,
        "description": description,
        "version": version,
        "category": category,
        "tags": tags,
    }
    with open(yaml_path, "w", encoding="utf-8") as f:
        yaml.dump(meta_data, f, default_flow_style=False, allow_unicode=True, sort_keys=False)
    return True


def sync_all_meta() -> dict:
    """遍历 skills/ 所有目录，补全缺失的 skill.yaml。

    Returns: { created: int, total: int, created_list: list[str] }
    """
    if not SKILLS_DIR.exists():
        return {"created": 0, "total": 0, "created_list": []}
    created_list: list[str] = []
    total = 0
    for d in sorted(SKILLS_DIR.iterdir()):
        if not d.is_dir():
            continue
        total += 1
        if ensure_skill_yaml(d):
            created_list.append(d.name)
    return {"created": len(created_list), "total": total, "created_list": created_list}


def search_skills(query: str) -> list[SkillMeta]:
    """按名称或标签搜索 skill"""
    query_lower = query.lower()
    results = []
    for meta in list_skills():
        if (
            query_lower in meta.name.lower()
            or query_lower in meta.description.lower()
            or query_lower in meta.category.lower()
            or any(query_lower in tag.lower() for tag in meta.tags)
        ):
            results.append(meta)
    return results


def import_skill_from_file(
    filepath: Path,
    name: str,
    description: str = "",
    tags: list[str] | None = None,
    category: str = "",
) -> Skill:
    """从外部文件导入 skill"""
    if not filepath.exists():
        raise FileNotFoundError(f"文件不存在: {filepath}")
    content = filepath.read_text(encoding="utf-8")
    return add_skill(
        name=name,
        description=description,
        content=content,
        tags=tags,
        category=category,
    )


def _discover_agent_skills(config: "AppConfig") -> dict[str, list[dict]]:
    """只读扫描所有已启用 Agent 目录，返回 skill_name -> [{ agent, path, is_dir, content }]。"""
    from skillmgr.config import get_enabled_agents

    enabled = get_enabled_agents(config)
    discovered: dict[str, list[dict]] = {}

    for agent_name, agent_conf in enabled.items():
        skill_dir = agent_conf.resolved_path()
        if not skill_dir.exists():
            continue
        for entry in sorted(skill_dir.iterdir(), key=lambda p: p.name):
            if entry.is_dir():
                skill_md = _find_skill_md(entry)
                if skill_md is None:
                    continue
                skill_name = entry.name
                content = skill_md.read_text(encoding="utf-8", errors="ignore")
                item = {"agent": agent_name, "path": entry, "is_dir": True, "content": content}
            elif entry.is_file() and entry.suffix == ".md":
                skill_name = entry.stem
                content = entry.read_text(encoding="utf-8", errors="ignore")
                item = {"agent": agent_name, "path": entry, "is_dir": False, "content": content}
            else:
                continue
            discovered.setdefault(skill_name, []).append(item)

    return discovered


def _extract_skill_summary(content: str, fallback: str = "") -> str:
    """优先从 frontmatter 提取 description，否则从正文首行提取摘要。"""
    fm = _parse_frontmatter(content)
    fm_desc = fm.get("description")
    if isinstance(fm_desc, str) and fm_desc.strip():
        return fm_desc.strip()[:160]
    return _extract_description(content) or fallback


def preview_scan(config: "AppConfig | None" = None) -> dict:
    """只读扫描所有已启用 Agent 目录，生成待人工审核的导入/回写预览（不修改中心仓库）。

    - 按具体 (agent, skill) 识别 scan_ignored 标记
    - 分类输出：
        * to_add: 仓库中尚未存在的新 skill（至少有一个未忽略的 Agent）
        * to_update: 单边本地修改（modified）且所有改动 Agent 一致，可安全回写
        * needs_review: 冲突 / 待确认 / 多 Agent 有不同改法（引导去「待确认 & 副本」处理）
        * ignored_entries: 本次扫描发现的、已按 (agent, skill) 标记忽略的条目（支持恢复）
        * skipped_count: 已一致 / 仅旧版 / 已暂不管理的 skill 数量
    """
    import hashlib
    from skillmgr.config import get_enabled_agents, load_config as _load_config
    from skillmgr.deploy_state import evaluate_skill_status, get_repo_head, load_agent_state

    config = config or _load_config()
    enabled = get_enabled_agents(config)
    discovered = _discover_agent_skills(config)
    repo_head = get_repo_head()
    agent_states = {agent_name: load_agent_state(agent_name) for agent_name in enabled}

    to_add: list[dict] = []
    to_update: list[dict] = []
    needs_review: list[dict] = []
    ignored_entries: list[dict] = []
    skipped_count = 0

    for skill_name, entries in sorted(discovered.items()):
        if not skill_exists(skill_name):
            agent_items: list[dict] = []
            active_fp_hashes: set[str] = set()
            default_source: str | None = None
            desc = ""

            for item in entries:
                agent_name = item["agent"]
                is_ignored = skill_name in agent_states[agent_name].scan_ignored
                patterns = collect_preserve_patterns([], item["path"] if item["is_dir"] else None)
                fp = compute_dir_fingerprint(item["path"], patterns)
                fp_digest = hashlib.sha1(
                    "\n".join(f"{k}:{v}" for k, v in sorted(fp.items())).encode("utf-8")
                ).hexdigest()[:8]
                item_desc = _extract_skill_summary(item["content"], fallback=skill_name)

                if is_ignored:
                    ignored_entries.append({
                        "agent": agent_name,
                        "skill_name": skill_name,
                        "description": item_desc,
                        "file_count": len(fp),
                    })
                else:
                    if default_source is None:
                        default_source = agent_name
                        desc = item_desc
                    active_fp_hashes.add(fp_digest)
                    agent_items.append({
                        "agent": agent_name,
                        "is_dir": item["is_dir"],
                        "file_count": len(fp),
                        "fingerprint_hash": fp_digest,
                        "description": item_desc,
                    })

            if agent_items:
                to_add.append({
                    "name": skill_name,
                    "description": desc,
                    "default_source_agent": default_source,
                    "agents": agent_items,
                    "divergent_agents": len(active_fp_hashes) > 1,
                })
            continue

        # 仓库中已存在：按完整指纹和基线只读评估
        repo_dir = _skill_dir(skill_name)
        meta = load_skill_meta(skill_name)
        if meta is None:
            continue
        patterns = collect_preserve_patterns(meta.preserve, repo_dir)
        repo_fp = compute_dir_fingerprint(repo_dir, patterns)

        changed_entries: list[dict] = []
        for item in entries:
            agent_name = item["agent"]
            status, _, _ = evaluate_skill_status(
                skill_name,
                repo_dir,
                item["path"],
                agent_states[agent_name],
                preserve_patterns=patterns,
                repo_fp=repo_fp,
                auto_adopt=False,
                repo_head=repo_head,
            )
            if status in ("installed", "outdated", "ignored"):
                continue
            local_fp = compute_dir_fingerprint(item["path"], patterns)
            changed_entries.append({
                **item,
                "status": status,
                "fp": local_fp,
                "fp_key": tuple(sorted(local_fp.items())),
            })

        if not changed_entries:
            skipped_count += 1
            continue

        unique_fps = {e["fp_key"] for e in changed_entries}
        all_clean_modified = all(e["status"] == "modified" for e in changed_entries)

        if len(unique_fps) == 1 and all_clean_modified:
            chosen = changed_entries[0]
            local_fp = chosen["fp"]
            repo_keys = set(repo_fp)
            local_keys = set(local_fp)
            common = repo_keys & local_keys
            to_update.append({
                "name": skill_name,
                "description": meta.description,
                "source_agent": chosen["agent"],
                "agents": [e["agent"] for e in changed_entries],
                "diff_summary": {
                    "added": len(local_keys - repo_keys),
                    "removed": len(repo_keys - local_keys),
                    "modified": sum(1 for k in common if repo_fp[k] != local_fp[k]),
                    "unchanged": sum(1 for k in common if repo_fp[k] == local_fp[k]),
                },
            })
        else:
            statuses_desc = sorted({e["status"] for e in changed_entries})
            reason = (
                "多 Agent 存在不同改法"
                if len(unique_fps) > 1
                else ("双端冲突" if "conflict" in statuses_desc else "待确认基线")
            )
            needs_review.append({
                "name": skill_name,
                "agents": [e["agent"] for e in changed_entries],
                "reason": reason,
            })

    return {
        "to_add": to_add,
        "to_update": to_update,
        "needs_review": needs_review,
        "ignored_entries": ignored_entries,
        "skipped_count": skipped_count,
        "summary": {
            "to_add": len(to_add),
            "to_update": len(to_update),
            "needs_review": len(needs_review),
            "ignored": len(ignored_entries),
            "skipped": skipped_count,
        },
    }


def preview_agent_skill_content(
    skill_name: str,
    agent_name: str,
    config: "AppConfig | None" = None,
    *,
    max_chars: int = 40000,
) -> dict:
    """读取指定 Agent 下某 skill（包括尚未入库的新 skill）的 SKILL.md 与受管文件清单，供审核预览。"""
    from skillmgr.config import load_config as _load_config
    from skillmgr.deploy_state import resolve_local_skill_path
    from skillmgr.sync import require_enabled_agent

    config = config or _load_config()
    agent_conf = require_enabled_agent(agent_name, config)
    local_path = resolve_local_skill_path(skill_name, agent_conf.resolved_path())
    if local_path is None:
        raise ValueError(f"Agent '{agent_name}' 中未找到 skill '{skill_name}'")

    if local_path.is_file():
        raw = local_path.read_text(encoding="utf-8", errors="replace")
        truncated = len(raw) > max_chars
        return {
            "skill_name": skill_name,
            "agent_name": agent_name,
            "is_dir": False,
            "content": raw[:max_chars] if truncated else raw,
            "truncated": truncated,
            "files": [local_path.name],
            "file_count": 1,
        }

    md_path = _find_skill_md(local_path)
    raw = md_path.read_text(encoding="utf-8", errors="replace") if md_path else ""
    truncated = len(raw) > max_chars
    patterns = collect_preserve_patterns([], local_path)
    files = sorted(rel for rel, _ in iter_managed_files(local_path, patterns, skip_top_meta=True))
    return {
        "skill_name": skill_name,
        "agent_name": agent_name,
        "is_dir": True,
        "content": raw[:max_chars] if truncated else raw,
        "truncated": truncated,
        "files": files[:200],
        "file_count": len(files),
        "files_truncated": len(files) > 200,
    }


def apply_scan_selection(
    items: list[dict],
    config: "AppConfig | None" = None,
) -> list[dict]:
    """仅对用户审核勾选的扫描项执行导入或回写中心仓库。

    items: [{"name": str, "action": "add" | "update", "source_agent": str}]
    """
    from skillmgr.config import load_config as _load_config
    from skillmgr.deploy_state import (
        get_repo_head,
        record_deploy_baseline,
        resolve_local_skill_path,
    )
    from skillmgr.sync import copy_managed_to_repo, require_enabled_agent

    config = config or _load_config()
    discovered = _discover_agent_skills(config)
    repo_head = get_repo_head()
    results: list[dict] = []

    for req in items:
        skill_name = req.get("name", "").strip()
        action = req.get("action", "").strip()
        source_agent = req.get("source_agent", "").strip()
        if not skill_name or not source_agent:
            raise ValueError("导入项缺少 name 或 source_agent")
        if action not in ("add", "update"):
            raise ValueError(f"不支持的导入动作 '{action}'（可选: add / update）")

        agent_conf = require_enabled_agent(source_agent, config)
        local_path = resolve_local_skill_path(skill_name, agent_conf.resolved_path())
        if local_path is None:
            raise ValueError(f"Agent '{source_agent}' 中未找到 skill '{skill_name}'")

        if action == "add":
            if skill_exists(skill_name):
                raise ValueError(f"Skill '{skill_name}' 已存在于中心仓库，不能重复新增")
            target_dir = _skill_dir(skill_name)
            if local_path.is_dir():
                shutil.copytree(local_path, target_dir, dirs_exist_ok=False, ignore=_import_ignore)
                ensure_skill_yaml(target_dir)
                _force_yaml_name(target_dir, skill_name)
            else:
                content = local_path.read_text(encoding="utf-8", errors="ignore")
                desc = _extract_skill_summary(content, fallback=skill_name)
                add_skill(name=skill_name, description=desc, content=content)

            new_meta = load_skill_meta(skill_name)
            patterns = collect_preserve_patterns(new_meta.preserve if new_meta else [], target_dir)
            repo_fp = compute_dir_fingerprint(target_dir, patterns)
            # 给来源 Agent 以及其他内容完全一致的 Agent 写入基线
            for entry in discovered.get(skill_name, []):
                if compute_dir_fingerprint(entry["path"], patterns) == repo_fp:
                    record_deploy_baseline(
                        agent_name=entry["agent"],
                        skill_name=skill_name,
                        baseline_files=repo_fp,
                        baseline_commit=repo_head,
                        adopted_from="scan_add",
                    )
            results.append({"name": skill_name, "action": "added", "source_agent": source_agent})
        else:
            meta = load_skill_meta(skill_name)
            if meta is None:
                raise ValueError(f"Skill '{skill_name}' 不存在于中心仓库，无法回写")
            repo_dir = _skill_dir(skill_name)
            copy_managed_to_repo(local_path, skill_name, preserve=meta.preserve)
            patterns = collect_preserve_patterns(meta.preserve, repo_dir)
            new_repo_fp = compute_dir_fingerprint(repo_dir, patterns)
            for entry in discovered.get(skill_name, []):
                if compute_dir_fingerprint(entry["path"], patterns) == new_repo_fp:
                    record_deploy_baseline(
                        agent_name=entry["agent"],
                        skill_name=skill_name,
                        baseline_files=new_repo_fp,
                        baseline_commit=repo_head,
                        adopted_from="scan_update",
                    )
            results.append({"name": skill_name, "action": "updated", "source_agent": source_agent})

    return results


def scan_and_import(
    config: "AppConfig | None" = None,
    allow_fork: bool = False,
) -> list[dict]:
    """扫描所有已启用 Agent 目录中的 skill，批量导入到中心仓库（CLI 直接模式；跳过按 Agent+skill 标记忽略的新 skill）。"""
    from skillmgr.config import get_enabled_agents, load_config as _load_config
    from skillmgr.deploy_state import (
        evaluate_skill_status,
        get_repo_head,
        load_agent_state,
        record_deploy_baseline,
        save_agent_state,
    )
    from skillmgr.sync import copy_managed_to_repo

    config = config or _load_config()
    enabled = get_enabled_agents(config)
    results: list[dict] = []

    discovered = _discover_agent_skills(config)

    device_id = config.device.id or "device"
    repo_head = get_repo_head()
    agent_states = {agent_name: load_agent_state(agent_name) for agent_name in enabled}
    dirty_agents: set[str] = set()

    for skill_name, entries in sorted(discovered.items()):
        if not skill_exists(skill_name):
            # 跳过按具体 Agent + skill 标记忽略的条目
            active_entries = [
                e for e in entries
                if skill_name not in agent_states[e["agent"]].scan_ignored
            ]
            if not active_entries:
                results.append({"name": skill_name, "action": "skipped", "source_agent": entries[0]["agent"]})
                continue
            first = active_entries[0]
            first_agent = first["agent"]
            target_dir = _skill_dir(skill_name)
            if first["is_dir"]:
                shutil.copytree(first["path"], target_dir, dirs_exist_ok=False, ignore=_import_ignore)
                ensure_skill_yaml(target_dir)
                _force_yaml_name(target_dir, skill_name)
            else:
                desc = _extract_skill_summary(first["content"], fallback=skill_name)
                add_skill(name=skill_name, description=desc, content=first["content"])

            new_meta = load_skill_meta(skill_name)
            patterns = collect_preserve_patterns(new_meta.preserve if new_meta else [], target_dir)
            repo_fp = compute_dir_fingerprint(target_dir, patterns)
            for item in active_entries:
                item_fp = compute_dir_fingerprint(item["path"], patterns)
                if item_fp == repo_fp:
                    record_deploy_baseline(
                        agent_name=item["agent"],
                        skill_name=skill_name,
                        baseline_files=repo_fp,
                        baseline_commit=repo_head,
                        adopted_from="scan_add",
                    )
                    agent_states[item["agent"]] = load_agent_state(item["agent"])

            results.append({"name": skill_name, "action": "added", "source_agent": first_agent})
            continue

        first_agent = entries[0]["agent"]

        # 仓库中已存在：按完整目录指纹和基线评估所有安装该 skill 的 Agent
        repo_dir = _skill_dir(skill_name)
        meta = load_skill_meta(skill_name)
        if meta is None:
            continue
        patterns = collect_preserve_patterns(meta.preserve, repo_dir)
        repo_fp = compute_dir_fingerprint(repo_dir, patterns)

        changed_entries: list[dict] = []
        for item in entries:
            agent_name = item["agent"]
            status, _, mutated = evaluate_skill_status(
                skill_name,
                repo_dir,
                item["path"],
                agent_states[agent_name],
                preserve_patterns=patterns,
                repo_fp=repo_fp,
                auto_adopt=True,
                repo_head=repo_head,
            )
            if mutated:
                dirty_agents.add(agent_name)
            if status in ("installed", "outdated", "ignored"):
                continue
            local_fp = compute_dir_fingerprint(item["path"], patterns)
            changed_entries.append({
                **item,
                "status": status,
                "fp": local_fp,
                "fp_key": tuple(sorted(local_fp.items())),
            })

        if not changed_entries:
            results.append({"name": skill_name, "action": "skipped", "source_agent": first_agent})
            continue

        unique_fps = {e["fp_key"] for e in changed_entries}
        all_clean_modified = all(e["status"] == "modified" for e in changed_entries)

        if len(unique_fps) == 1 and all_clean_modified:
            # 明确的单一本地修改（基于当前仓库版本）→ 安全回写中心仓库
            chosen = changed_entries[0]
            copy_managed_to_repo(chosen["path"], skill_name, preserve=meta.preserve)
            new_repo_fp = compute_dir_fingerprint(repo_dir, patterns)
            for item in changed_entries:
                record_deploy_baseline(
                    agent_name=item["agent"],
                    skill_name=skill_name,
                    baseline_files=new_repo_fp,
                    baseline_commit=repo_head,
                    adopted_from="scan_update",
                )
                agent_states[item["agent"]] = load_agent_state(item["agent"])
            results.append({
                "name": skill_name,
                "action": "updated",
                "source_agent": chosen["agent"],
                "agents": [e["agent"] for e in changed_entries],
            })
            continue

        if allow_fork:
            # 显式开启兼容旧 fork 模式时，才生成 <skill>-<device_id>
            chosen = changed_entries[0]
            fork_name = f"{skill_name}-{device_id}"
            fork_dir = _skill_dir(fork_name)
            if skill_exists(fork_name):
                fork_fp = compute_dir_fingerprint(fork_dir, patterns)
                if fork_fp == chosen["fp"]:
                    results.append({"name": skill_name, "action": "skipped", "source_agent": chosen["agent"]})
                    continue
                if chosen["is_dir"]:
                    shutil.rmtree(fork_dir)
                    shutil.copytree(chosen["path"], fork_dir, dirs_exist_ok=False, ignore=_import_ignore)
                    ensure_skill_yaml(fork_dir)
                    _force_yaml_name(fork_dir, fork_name)
                else:
                    md_path = _find_skill_md(fork_dir) or (fork_dir / "SKILL.md")
                    md_path.write_text(chosen["content"], encoding="utf-8")
                    _force_yaml_name(fork_dir, fork_name)
            else:
                if chosen["is_dir"]:
                    shutil.copytree(chosen["path"], fork_dir, dirs_exist_ok=False, ignore=_import_ignore)
                    ensure_skill_yaml(fork_dir)
                    _force_yaml_name(fork_dir, fork_name)
                else:
                    desc = _extract_description(chosen["content"])
                    add_skill(name=fork_name, description=desc, content=chosen["content"])
            results.append({
                "name": skill_name,
                "action": "forked",
                "source_agent": chosen["agent"],
                "forked_as": fork_name,
            })
            continue

        # 默认：冲突 / 待确认 / 多 Agent 不同改法 → 提示人工查看 diff 后处理
        statuses_desc = sorted({e["status"] for e in changed_entries})
        reason = (
            "多 Agent 存在不同改法"
            if len(unique_fps) > 1
            else ("双端冲突" if "conflict" in statuses_desc else "待确认基线")
        )
        results.append({
            "name": skill_name,
            "action": "needs_review",
            "source_agent": changed_entries[0]["agent"],
            "agents": [e["agent"] for e in changed_entries],
            "reason": reason,
        })

    for agent_name in dirty_agents:
        save_agent_state(agent_states[agent_name])

    return results


def _force_yaml_name(skill_dir: Path, name: str) -> None:
    """确保 skill_dir/skill.yaml 中的 name 字段 = 给定名称。"""
    yaml_path = skill_dir / "skill.yaml"
    if not yaml_path.exists():
        return
    try:
        with open(yaml_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
        if not isinstance(data, dict):
            data = {}
        data["name"] = name
        if data.get("description") is None:
            data["description"] = name
        with open(yaml_path, "w", encoding="utf-8") as f:
            yaml.dump(data, f, default_flow_style=False, allow_unicode=True, sort_keys=False)
    except Exception:
        pass


def _extract_description(content: str) -> str:
    """从 markdown 内容中提取简短描述"""
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # 去掉 markdown 引用符号
        if line.startswith(">"):
            line = line[1:].strip()
        return line[:120]
    return ""
