"""同步引擎 - 负责 skill 在中心仓库与本地 Agent 之间的同步"""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

import yaml

from skillmgr.adapters import ADAPTERS, get_adapter
from skillmgr.config import REGISTRY_DIR, SKILLS_DIR, get_enabled_agents, load_config
from skillmgr.deploy_state import (
    compute_dir_diff,
    evaluate_skill_status,
    get_repo_head,
    load_agent_state,
    record_deploy_baseline,
    remove_deploy_baseline,
    resolve_local_skill_path,
    save_agent_state,
    set_skill_ignored,
)
from skillmgr.file_rules import (
    collect_preserve_patterns,
    compute_dir_fingerprint,
    is_ignored_part,
    is_ignored_relpath,
    is_preserved_relpath,
    is_top_level_meta_or_main_md,
    iter_managed_files,
)
from skillmgr.models import AgentConfig, AgentStatus, AppConfig, DeviceReport, SkillSyncStatus
from skillmgr.registry import _find_skill_md, list_skills, load_skill, load_skill_meta, remove_skill, save_skill


def deploy_skill_to_agent(
    skill_name: str,
    agent_name: str,
    config: AppConfig | None = None,
) -> tuple[bool, str]:
    """将 skill 部署到指定 Agent

    Returns:
        (是否有变更, 消息)
    """
    config = config or load_config()
    skill = load_skill(skill_name)
    if skill is None:
        return False, f"Skill '{skill_name}' 不存在于中心仓库"

    # 获取 Agent 配置
    agent_conf = config.agents.get(agent_name)
    if agent_conf is None or not agent_conf.enabled:
        return False, f"Agent '{agent_name}' 未启用"

    # 获取适配器并安装
    adapter_cls = get_adapter(agent_name)
    adapter = adapter_cls()
    target_dir = agent_conf.resolved_path()
    changed = adapter.install_skill(skill, target_dir)

    # 部署完成后刷新本机基线（以实际部署后的本地指纹记录，兼容目标端保留的 Windows Junction 等特殊挂载）
    repo_dir = Path(skill.source_dir) if skill.source_dir else (SKILLS_DIR / skill_name)
    if repo_dir.is_dir():
        preserve_patterns = collect_preserve_patterns(skill.meta.preserve, repo_dir)
        local_path = resolve_local_skill_path(skill_name, target_dir, adapter.skill_file_ext)
        baseline_fp = (
            compute_dir_fingerprint(local_path, preserve_patterns)
            if local_path is not None
            else compute_dir_fingerprint(repo_dir, preserve_patterns)
        )
        record_deploy_baseline(
            agent_name=agent_name,
            skill_name=skill_name,
            baseline_files=baseline_fp,
            baseline_commit=get_repo_head(),
            adopted_from="deploy",
        )

    if changed:
        return True, f"已部署 '{skill_name}' → {agent_name} ({target_dir})"
    return False, f"'{skill_name}' 在 {agent_name} 中已是最新"


def deploy_skill(
    skill_name: str,
    agent_names: list[str] | None = None,
    config: AppConfig | None = None,
) -> list[tuple[str, bool, str]]:
    """将 skill 部署到指定 Agent（不指定则部署到所有已启用 Agent）

    Returns:
        [(agent_name, changed, message), ...]
    """
    config = config or load_config()
    skill = load_skill(skill_name)
    if skill is None:
        return [("*", False, f"Skill '{skill_name}' 不存在")]

    results = []
    if agent_names:
        for agent_name in agent_names:
            changed, msg = deploy_skill_to_agent(skill_name, agent_name, config)
            results.append((agent_name, changed, msg))
    else:
        enabled = get_enabled_agents(config)
        for agent_name in enabled:
            changed, msg = deploy_skill_to_agent(skill_name, agent_name, config)
            results.append((agent_name, changed, msg))
    return results


def deploy_batch(
    skill_names: list[str] | None = None,
    agent_names: list[str] | None = None,
    config: AppConfig | None = None,
) -> list[tuple[str, str, bool, str]]:
    """批量部署：指定的 skill 到指定的 Agent

    skill_names 为空则所有 skill，agent_names 为空则所有已启用 Agent。

    Returns:
        [(skill_name, agent_name, changed, message), ...]
    """
    config = config or load_config()
    all_skills = list_skills()
    target_skills = all_skills if not skill_names else [m for m in all_skills if m.name in skill_names]
    results = []
    for meta in target_skills:
        for agent_name, changed, msg in deploy_skill(meta.name, agent_names, config):
            results.append((meta.name, agent_name, changed, msg))
    return results


def get_sync_status(
    config: AppConfig | None = None,
    auto_adopt: bool = True,
) -> tuple[list[SkillSyncStatus], list[str]]:
    """获取所有 skill 在所有 Agent 上的细粒度同步状态（含首次自动基线认领）"""
    config = config or load_config()
    all_skills = list_skills()
    enabled = get_enabled_agents(config)
    statuses: list[SkillSyncStatus] = []

    enabled_agent_names = sorted(enabled.keys())
    if not all_skills or not enabled:
        return statuses, enabled_agent_names

    repo_head = get_repo_head()

    # 预先为每个仓库 skill 计算一次 preserve 规则和指纹，避免按 Agent 重复扫描磁盘
    repo_cache: dict[str, tuple[Path, tuple[str, ...], dict[str, str]]] = {}
    for meta in all_skills:
        repo_dir = SKILLS_DIR / meta.name
        patterns = collect_preserve_patterns(meta.preserve, repo_dir if repo_dir.is_dir() else None)
        repo_fp = compute_dir_fingerprint(repo_dir, patterns) if repo_dir.is_dir() else {}
        repo_cache[meta.name] = (repo_dir, patterns, repo_fp)

    # 按 Agent 批量读取/写回基线，避免频繁磁盘 IO
    agent_states = {agent_name: load_agent_state(agent_name) for agent_name in enabled}
    dirty_agents: set[str] = set()
    adapters = {agent_name: get_adapter(agent_name)() for agent_name in enabled}
    target_dirs = {agent_name: agent_conf.resolved_path() for agent_name, agent_conf in enabled.items()}

    for meta in all_skills:
        repo_dir, patterns, repo_fp = repo_cache[meta.name]
        for agent_name in enabled:
            adapter = adapters[agent_name]
            target_dir = target_dirs[agent_name]
            local_path = resolve_local_skill_path(meta.name, target_dir, adapter.skill_file_ext)

            if local_path is not None and repo_dir.is_dir():
                status, baseline, mutated = evaluate_skill_status(
                    meta.name,
                    repo_dir,
                    local_path,
                    agent_states[agent_name],
                    preserve_patterns=patterns,
                    repo_fp=repo_fp,
                    auto_adopt=auto_adopt,
                    repo_head=repo_head,
                )
                if mutated:
                    dirty_agents.add(agent_name)
                statuses.append(SkillSyncStatus(
                    skill_name=meta.name,
                    agent_name=agent_name,
                    status=status,
                    repo_version=meta.version,
                    baseline_commit=baseline.baseline_commit if baseline else None,
                    adopted_from=baseline.adopted_from if baseline else None,
                ))
            elif adapter.is_skill_installed(meta.name, target_dir):
                statuses.append(SkillSyncStatus(
                    skill_name=meta.name,
                    agent_name=agent_name,
                    status="installed",
                    repo_version=meta.version,
                ))
            else:
                statuses.append(SkillSyncStatus(
                    skill_name=meta.name,
                    agent_name=agent_name,
                    status="missing",
                    repo_version=meta.version,
                ))

    for agent_name in dirty_agents:
        save_agent_state(agent_states[agent_name])

    return statuses, enabled_agent_names


# ---------------------------------------------------------------------------
# 以 Agent 为视角的管理操作
# ---------------------------------------------------------------------------

def require_enabled_agent(agent_name: str, config: AppConfig) -> AgentConfig:
    """校验 Agent 存在且已启用，返回其配置，否则抛 ValueError"""
    agent_conf = config.agents.get(agent_name)
    if agent_conf is None:
        from skillmgr.adapters import ADAPTERS
        known = ", ".join(sorted(ADAPTERS))
        raise ValueError(f"未知 Agent '{agent_name}'（支持: {known}）")
    if not agent_conf.enabled:
        raise ValueError(f"Agent '{agent_name}' 未启用，请编辑 config.yaml 开启")
    return agent_conf


def agent_installed_skills(agent_name: str, config: AppConfig | None = None) -> list[str]:
    """实时扫描该 Agent 的 skill 目录，返回已装 skill 名单"""
    config = config or load_config()
    agent_conf = require_enabled_agent(agent_name, config)
    adapter = get_adapter(agent_name)()
    return adapter.list_installed_skills(agent_conf.resolved_path())


_PROTECTED_STATUS_LABELS: dict[str, str] = {
    "modified": "本地已修改",
    "conflict": "双端冲突",
    "unadopted": "待确认",
    "ignored": "暂不管理",
}


def update_agent_skills(
    agent_name: str,
    skill_names: list[str] | None = None,
    config: AppConfig | None = None,
    force: bool = False,
    *,
    outdated_only: bool = False,
) -> list[tuple[str, bool, str]]:
    """把该 Agent 已装（或指定）的 skill 更新到仓库最新版

    安全策略（默认 force=False 且更新全部已装 skill 时）：
    - 仅更新状态为 outdated（本地未改、仓库有新版）的 skill
    - 已是最新（installed）直接跳过
    - 本地已修改 / 双端冲突 / 待确认 / 暂不管理 一律跳过保护，不静默覆盖
    - 仓库外的已装 skill 跳过并在结果中注明
    - 显式指定 skill_names 或 force=True 时强制覆盖部署
    - outdated_only=True 对指定目标重新检查状态，仅部署 outdated

    Returns:
        [(skill_name, changed, message), ...]
    """
    if outdated_only and force:
        raise ValueError("outdated_only 不能与 force 同时使用")
    config = config or load_config()
    agent_conf = require_enabled_agent(agent_name, config)

    installed = agent_installed_skills(agent_name, config)
    repo_metas = {m.name: m for m in list_skills()}
    repo_names = set(repo_metas.keys())

    if skill_names is None:
        targets = [n for n in installed if n in repo_names]
    else:
        targets = list(dict.fromkeys(skill_names))
        if not outdated_only:
            for name in targets:
                if name not in repo_names:
                    raise ValueError(f"Skill '{name}' 不存在于中心仓库")

    results: list[tuple[str, bool, str]] = []

    if outdated_only or (skill_names is None and not force):
        adapter = get_adapter(agent_name)()
        target_dir = agent_conf.resolved_path()
        state = load_agent_state(agent_name)
        repo_head = get_repo_head()
        state_dirty = False

        for name in targets:
            if outdated_only and (name not in repo_names or name not in installed):
                results.append((name, False, f"'{name}' 已不在仓库或未安装，跳过"))
                continue
            repo_dir = SKILLS_DIR / name
            local_path = resolve_local_skill_path(name, target_dir, adapter.skill_file_ext)
            if local_path is None or not repo_dir.is_dir():
                if outdated_only:
                    results.append((name, False, f"'{name}' 无法确认当前版本，跳过"))
                    continue
                # 兜底（如单元测试 mock 环境没有真实磁盘目录）
                changed, msg = deploy_skill_to_agent(name, agent_name, config)
                results.append((name, changed, msg))
                continue

            meta = repo_metas[name]
            patterns = collect_preserve_patterns(meta.preserve, repo_dir)
            status, _, mutated = evaluate_skill_status(
                name,
                repo_dir,
                local_path,
                state,
                preserve_patterns=patterns,
                auto_adopt=True,
                repo_head=repo_head,
            )
            if mutated:
                state_dirty = True

            if status == "installed":
                results.append((name, False, f"'{name}' 在 {agent_name} 中已是最新"))
            elif status == "outdated":
                if state_dirty:
                    save_agent_state(state)
                    state_dirty = False
                changed, msg = deploy_skill_to_agent(name, agent_name, config)
                # deploy_skill_to_agent 会直接落盘更新基线，同步刷新内存态避免覆盖回去
                state = load_agent_state(agent_name)
                results.append((name, changed, msg))
            elif status in _PROTECTED_STATUS_LABELS:
                label = _PROTECTED_STATUS_LABELS[status]
                results.append((
                    name,
                    False,
                    f"'{name}' 状态为「{label}」，已跳过保护（请在待确认面板查看 diff 后处理）",
                ))
            elif outdated_only:
                results.append((name, False, f"'{name}' 当前状态无法安全更新，跳过"))
            else:
                changed, msg = deploy_skill_to_agent(name, agent_name, config)
                state = load_agent_state(agent_name)
                results.append((name, changed, msg))

        if state_dirty:
            save_agent_state(state)
    else:
        for name in targets:
            changed, msg = deploy_skill_to_agent(name, agent_name, config)
            results.append((name, changed, msg))

    for name in installed:
        if name not in repo_names and skill_names is None:
            results.append((name, False, f"'{name}' 不在中心仓库，跳过（可先运行 skillmgr scan 导入）"))
    return results


def mirror_agent(
    source_agent: str,
    target_agent: str,
    prune: bool = False,
    config: AppConfig | None = None,
) -> dict:
    """把 source Agent 的 skill 集合同步到 target Agent

    - source 已装且仓库中存在、target 未装 → 部署
    - source 已装但不在仓库 → 跳过（skipped）
    - prune=True：target 已装但 source 未装 → 卸载

    Returns:
        {"installed": [(skill, changed, msg)], "uninstalled": [(skill, changed, msg)], "skipped": [skill]}
    """
    config = config or load_config()
    require_enabled_agent(source_agent, config)
    require_enabled_agent(target_agent, config)

    source_installed = set(agent_installed_skills(source_agent, config))
    target_installed = set(agent_installed_skills(target_agent, config))
    repo_names = {m.name for m in list_skills()}

    installed: list[tuple[str, bool, str]] = []
    uninstalled: list[tuple[str, bool, str]] = []
    skipped: list[str] = []

    for name in sorted(source_installed):
        if name not in repo_names:
            skipped.append(name)
            continue
        if name in target_installed:
            continue
        changed, msg = deploy_skill_to_agent(name, target_agent, config)
        installed.append((name, changed, msg))

    if prune:
        for name in sorted(target_installed - source_installed):
            changed, msg = uninstall_skill_from_agent(name, target_agent, config)
            uninstalled.append((name, changed, msg))

    return {"installed": installed, "uninstalled": uninstalled, "skipped": skipped}


def uninstall_skill_from_agent(
    skill_name: str,
    agent_name: str,
    config: AppConfig | None = None,
) -> tuple[bool, str]:
    """从指定 Agent 卸载 skill

    Returns:
        (是否有变更, 消息)
    """
    config = config or load_config()
    agent_conf = config.agents.get(agent_name)
    if agent_conf is None or not agent_conf.enabled:
        return False, f"Agent '{agent_name}' 未启用"

    adapter_cls = get_adapter(agent_name)
    adapter = adapter_cls()
    target_dir = agent_conf.resolved_path()

    if not adapter.is_skill_installed(skill_name, target_dir):
        return False, f"Skill '{skill_name}' 未安装在 {agent_name}"

    removed = adapter.uninstall_skill(skill_name, target_dir)
    if removed:
        remove_deploy_baseline(agent_name, skill_name)
        return True, f"已从 {agent_name} 卸载 '{skill_name}'"
    return False, f"卸载失败"


def delete_repo_skills(
    skill_names: list[str],
    uninstall_from_agents: bool = False,
    config: AppConfig | None = None,
) -> dict:
    """从中心仓库永久删除一个或多个 skill，可选同时从本机已启用 Agent 中卸载。

    - 无论是否卸载本机副本，都会清理 `.skillmgr/deploy-state` 中的旧基线与上游缓存条目；
    - 不自动 git commit/push，用户可在确认后通过 Push 同步到远端（Push 前可随时用 Git 恢复）。
    """
    unique_names: list[str] = []
    seen: set[str] = set()
    for raw in skill_names:
        name = (raw or "").strip()
        if name and name not in seen:
            seen.add(name)
            unique_names.append(name)

    if not unique_names:
        raise ValueError("请至少指定一个要删除的 skill")

    config = config or load_config()
    enabled = get_enabled_agents(config)

    deleted: list[str] = []
    not_found: list[str] = []
    uninstalled: list[dict] = []

    for name in unique_names:
        if "/" in name or "\\" in name or name in (".", ".."):
            raise ValueError(f"非法 skill 名称: {name!r}")

        repo_dir = SKILLS_DIR / name
        if not repo_dir.exists():
            not_found.append(name)
            continue

        # 1. 可选：同时从本机所有已安装该 skill 的 Agent 卸载；否则仅清理旧基线
        for agent_name, agent_conf in enabled.items():
            if uninstall_from_agents:
                adapter = get_adapter(agent_name)()
                if adapter.is_skill_installed(name, agent_conf.resolved_path()):
                    changed, msg = uninstall_skill_from_agent(name, agent_name, config)
                    uninstalled.append({
                        "skill_name": name,
                        "agent_name": agent_name,
                        "changed": changed,
                        "message": msg,
                    })
                else:
                    remove_deploy_baseline(agent_name, name)
            else:
                remove_deploy_baseline(agent_name, name)

        # 2. 删除中心仓库目录
        if remove_skill(name):
            deleted.append(name)
        else:
            not_found.append(name)

    # 3. 清理上游检查缓存中已删除的条目（静默容错）
    if deleted:
        try:
            from skillmgr.upstream import UPSTREAM_CACHE_FILE
            import json
            if UPSTREAM_CACHE_FILE.exists():
                payload = json.loads(UPSTREAM_CACHE_FILE.read_text(encoding="utf-8"))
                skills_map = payload.get("skills") if isinstance(payload, dict) else None
                if isinstance(skills_map, dict):
                    changed_cache = False
                    for name in deleted:
                        if name in skills_map:
                            skills_map.pop(name, None)
                            changed_cache = True
                    if changed_cache:
                        UPSTREAM_CACHE_FILE.write_text(
                            json.dumps(payload, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
        except Exception:
            pass

    uninstalled_ok = sum(1 for u in uninstalled if u["changed"])
    parts = [f"已从中心仓库删除 {len(deleted)} 个 skill"]
    if uninstall_from_agents:
        parts.append(f"同时从本机 Agent 卸载 {uninstalled_ok} 项")
    if not_found:
        parts.append(f"{len(not_found)} 个不存在已跳过")

    return {
        "success": len(deleted) > 0,
        "deleted": deleted,
        "not_found": not_found,
        "uninstalled": uninstalled,
        "message": "，".join(parts) + "（点击 Push 可同步删除到远端仓库）",
    }


# ---------------------------------------------------------------------------
# 受管文件回写、Diff 与待确认/冲突解决
# ---------------------------------------------------------------------------

def copy_managed_to_repo(
    source_path: Path,
    skill_name: str,
    preserve: list[str] | None = None,
) -> None:
    """将源目录（或扁平 .md 文件）的受管文件回写到中心仓库 skills/<skill_name>。

    - 保留仓库已有的 skill.yaml 元数据（仅更新 updated 日期）
    - 跳过 .git / __pycache__ / *.pyc 等噪音文件与 .env* 等受保护私有文件
    - 保护仓库中可能存在的受保护私有文件不被误删
    - 保持仓库原有主文件大小写（SKILL.md / skill.md）
    """
    repo_dir = SKILLS_DIR / skill_name
    repo_dir.mkdir(parents=True, exist_ok=True)
    meta = load_skill_meta(skill_name)
    preserve_list = list(preserve if preserve is not None else (meta.preserve if meta else []))
    patterns = collect_preserve_patterns(preserve_list, repo_dir)

    existing_md = _find_skill_md(repo_dir)
    target_md = existing_md if existing_md is not None else (repo_dir / "SKILL.md")

    if source_path.is_file():
        content = source_path.read_text(encoding="utf-8", errors="replace")
        target_md.write_text(content, encoding="utf-8")
    elif source_path.is_dir():
        # 1. 复制主 SKILL.md / skill.md
        src_md = _find_skill_md(source_path)
        if src_md is not None:
            content = src_md.read_text(encoding="utf-8", errors="replace")
            target_md.write_text(content, encoding="utf-8")

        # 2. 复制其他受管文件（os.walk 剪枝跳过 node_modules/.git/__pycache__/.venv 等）
        expected_files: set[str] = set()
        expected_dirs: set[str] = set()
        for rel_posix, item in iter_managed_files(
            source_path,
            patterns,
            skip_top_meta=True,
            skip_top_main_md=True,
        ):
            expected_files.add(rel_posix)
            rel = Path(rel_posix)
            for parent in rel.parents:
                if parent != Path("."):
                    expected_dirs.add(parent.as_posix())
            target = repo_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)

        # 3. 清理仓库中源端已删除的非受保护文件（os.walk 剪枝）
        import os as _os
        protected_dirs: set[str] = set()
        candidate_dirs: list[Path] = []
        repo_str = str(repo_dir)

        for dirpath, dirnames, filenames in _os.walk(repo_str):
            rel_dir = _os.path.relpath(dirpath, repo_str)
            rel_dir_posix = "" if rel_dir == "." else rel_dir.replace("\\", "/")

            kept_dirs: list[str] = []
            for dname in dirnames:
                d_rel = f"{rel_dir_posix}/{dname}" if rel_dir_posix else dname
                if is_ignored_part(dname) or is_preserved_relpath(d_rel, patterns):
                    protected_dirs.add(d_rel)
                    for parent in Path(d_rel).parents:
                        if parent != Path("."):
                            protected_dirs.add(parent.as_posix())
                    continue
                kept_dirs.append(dname)
                candidate_dirs.append(Path(dirpath) / dname)
            dirnames[:] = kept_dirs

            for fname in filenames:
                rel_posix = f"{rel_dir_posix}/{fname}" if rel_dir_posix else fname
                if is_top_level_meta_or_main_md(rel_posix):
                    continue
                if is_ignored_part(fname) or is_preserved_relpath(rel_posix, patterns):
                    for parent in Path(rel_posix).parents:
                        if parent != Path("."):
                            protected_dirs.add(parent.as_posix())
                    continue
                if rel_posix not in expected_files:
                    (Path(dirpath) / fname).unlink()

        candidate_dirs.sort(key=lambda p: len(p.relative_to(repo_dir).parts), reverse=True)
        for item in candidate_dirs:
            rel_posix = item.relative_to(repo_dir).as_posix()
            if rel_posix in expected_dirs or rel_posix in protected_dirs:
                continue
            try:
                if not any(item.iterdir()):
                    item.rmdir()
            except OSError:
                pass
    else:
        raise FileNotFoundError(f"源路径不存在: {source_path}")

    # 刷新 skill.yaml 的 updated 字段，保留原有分类/描述/标签
    updated_skill = load_skill(skill_name)
    if updated_skill is not None:
        updated_skill.meta.updated = date.today().isoformat()
        save_skill(updated_skill)


def diff_agent_skill(
    skill_name: str,
    agent_name: str,
    config: AppConfig | None = None,
    *,
    full: bool = False,
) -> dict:
    """查看中心仓库与指定 Agent 本地安装的受管文件差异。"""
    config = config or load_config()
    agent_conf = require_enabled_agent(agent_name, config)

    meta = load_skill_meta(skill_name)
    repo_dir = SKILLS_DIR / skill_name
    if meta is None or not repo_dir.is_dir():
        raise ValueError(f"Skill '{skill_name}' 不存在于中心仓库")

    adapter = get_adapter(agent_name)()
    target_dir = agent_conf.resolved_path()
    local_path = resolve_local_skill_path(skill_name, target_dir, adapter.skill_file_ext)
    if local_path is None:
        raise ValueError(f"Skill '{skill_name}' 未安装在 {agent_name}")

    patterns = collect_preserve_patterns(meta.preserve, repo_dir)
    state = load_agent_state(agent_name)
    status, baseline, mutated = evaluate_skill_status(
        skill_name,
        repo_dir,
        local_path,
        state,
        preserve_patterns=patterns,
        auto_adopt=True,
    )
    if mutated:
        save_agent_state(state)

    diff_data = compute_dir_diff(
        repo_dir,
        local_path,
        preserve_patterns=patterns,
        label_a=f"repo/{skill_name}",
        label_b=f"{agent_name}/{skill_name}",
        max_diff_lines=None if full else 1000,
    )
    return {
        "skill_name": skill_name,
        "agent_name": agent_name,
        "status": status,
        "baseline_commit": baseline.baseline_commit if baseline else None,
        "adopted_from": baseline.adopted_from if baseline else None,
        **diff_data,
    }


def resolve_agent_skill(
    skill_name: str,
    agent_name: str,
    action: str,
    config: AppConfig | None = None,
) -> dict:
    """处理待确认 / 本地已修改 / 双端冲突 / 暂不管理状态。

    action:
    - "use_repo": 以仓库为准，覆盖 Agent 本地并写入基线
    - "use_local": 以本地为准，回写中心仓库（保留 skill.yaml，不生成副本）并更新该 Agent 基线
    - "ignore": 标记为『暂不管理』，一键更新永久跳过
    - "unignore": 取消『暂不管理』，重新进入状态评估
    """
    config = config or load_config()
    agent_conf = require_enabled_agent(agent_name, config)

    meta = load_skill_meta(skill_name)
    repo_dir = SKILLS_DIR / skill_name
    if meta is None or not repo_dir.is_dir():
        raise ValueError(f"Skill '{skill_name}' 不存在于中心仓库")

    adapter = get_adapter(agent_name)()
    target_dir = agent_conf.resolved_path()
    local_path = resolve_local_skill_path(skill_name, target_dir, adapter.skill_file_ext)

    if action == "use_repo":
        changed, msg = deploy_skill_to_agent(skill_name, agent_name, config)
        return {
            "success": True,
            "action": action,
            "status": "installed",
            "changed": changed,
            "message": f"已以仓库为准覆盖 {agent_name}/{skill_name}（{msg}）",
        }

    if action == "use_local":
        if local_path is None:
            raise ValueError(f"Skill '{skill_name}' 未安装在 {agent_name}，无法回写")
        copy_managed_to_repo(local_path, skill_name, preserve=meta.preserve)
        patterns = collect_preserve_patterns(meta.preserve, repo_dir)
        new_repo_fp = compute_dir_fingerprint(repo_dir, patterns)
        record_deploy_baseline(
            agent_name=agent_name,
            skill_name=skill_name,
            baseline_files=new_repo_fp,
            baseline_commit=get_repo_head(),
            adopted_from="adopt_local",
        )
        return {
            "success": True,
            "action": action,
            "status": "installed",
            "changed": True,
            "message": f"已将 {agent_name}/{skill_name} 回写为中心仓库最新版（其他 Agent 的旧版或不同改法可单独处理）",
        }

    if action == "ignore":
        set_skill_ignored(agent_name, skill_name, ignored=True)
        return {
            "success": True,
            "action": action,
            "status": "ignored",
            "changed": True,
            "message": f"已将 {agent_name}/{skill_name} 标记为暂不管理",
        }

    if action == "unignore":
        set_skill_ignored(agent_name, skill_name, ignored=False)
        new_status = "missing"
        if local_path is not None:
            patterns = collect_preserve_patterns(meta.preserve, repo_dir)
            state = load_agent_state(agent_name)
            new_status, _, mutated = evaluate_skill_status(
                skill_name,
                repo_dir,
                local_path,
                state,
                preserve_patterns=patterns,
                auto_adopt=True,
            )
            if mutated:
                save_agent_state(state)
        return {
            "success": True,
            "action": action,
            "status": new_status,
            "changed": True,
            "message": f"已恢复管理 {agent_name}/{skill_name}（当前状态: {new_status}）",
        }

    raise ValueError(f"不支持的解决动作 '{action}'（可选: use_repo / use_local / ignore / unignore）")


# ---------------------------------------------------------------------------
# 设备注册表
# ---------------------------------------------------------------------------

def generate_device_report(config: AppConfig | None = None) -> DeviceReport:
    """生成本设备的 skill 安装状态报告"""
    config = config or load_config()
    agents_status: dict[str, AgentStatus] = {}

    for agent_name, agent_conf in config.agents.items():
        if not agent_conf.enabled:
            agents_status[agent_name] = AgentStatus(enabled=False)
            continue

        adapter_cls = get_adapter(agent_name)
        adapter = adapter_cls()
        target_dir = agent_conf.resolved_path()
        installed = adapter.list_installed_skills(target_dir)
        agents_status[agent_name] = AgentStatus(enabled=True, installed_skills=installed)

    return DeviceReport(
        device_id=config.device.id,
        device_name=config.device.name,
        device_type=config.device.type,
        agents=agents_status,
        last_report=date.today().isoformat(),
    )


def save_device_report(report: DeviceReport) -> Path:
    """保存设备报告到注册表目录"""
    REGISTRY_DIR.mkdir(parents=True, exist_ok=True)
    filepath = REGISTRY_DIR / f"{report.device_id}.yaml"
    data = report.model_dump()
    with open(filepath, "w", encoding="utf-8") as f:
        yaml.dump(data, f, default_flow_style=False, allow_unicode=True, sort_keys=False)
    return filepath


def load_all_device_reports() -> list[DeviceReport]:
    """加载所有设备的报告"""
    if not REGISTRY_DIR.exists():
        return []
    reports = []
    for f in sorted(REGISTRY_DIR.iterdir()):
        if f.suffix == ".yaml" and f.stem != ".gitkeep":
            try:
                with open(f, "r", encoding="utf-8") as fh:
                    data = yaml.safe_load(fh) or {}
                reports.append(DeviceReport(**data))
            except Exception:
                continue
    return reports


def load_device_report(device_id: str) -> DeviceReport | None:
    """加载单个设备的报告"""
    filepath = REGISTRY_DIR / f"{device_id}.yaml"
    if not filepath.exists():
        return None
    with open(filepath, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return DeviceReport(**data)
