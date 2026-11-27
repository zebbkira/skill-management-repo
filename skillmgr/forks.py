"""设备副本（<skill>-<device_id>）的检测、对比、采纳与丢弃。"""

from __future__ import annotations

import shutil
from pathlib import Path

from skillmgr.config import SKILLS_DIR, get_enabled_agents, load_config
from skillmgr.deploy_state import compute_dir_diff, resolve_local_skill_path
from skillmgr.file_rules import collect_preserve_patterns, compute_dir_fingerprint
from skillmgr.models import AppConfig
from skillmgr.registry import list_skills, load_skill_meta, remove_skill
from skillmgr.sync import copy_managed_to_repo, load_all_device_reports


def _known_device_ids(config: AppConfig | None = None) -> list[str]:
    """收集所有已知设备 ID（设备注册表 + 当前设备配置），按长度倒序便于后缀匹配。"""
    ids: set[str] = set()
    for report in load_all_device_reports():
        if report.device_id:
            ids.add(report.device_id)
    if config and config.device.id:
        ids.add(config.device.id)
    return sorted(ids, key=len, reverse=True)


def parse_fork_name(
    skill_name: str,
    repo_names: set[str],
    device_ids: list[str],
) -> tuple[str, str] | None:
    """如果 skill_name 形如 `<base>-<device_id>` 且 `<base>` 也在仓库中，返回 `(base, device_id)`。"""
    for dev_id in device_ids:
        suffix = f"-{dev_id}"
        if skill_name.endswith(suffix) and len(skill_name) > len(suffix):
            base_name = skill_name[:-len(suffix)]
            if base_name in repo_names:
                return base_name, dev_id
    return None


def list_skill_forks(config: AppConfig | None = None) -> list[dict]:
    """列出仓库中所有 `<base>-<device_id>` 设备副本及其与主版本的差异摘要。"""
    config = config or load_config()
    metas = list_skills()
    repo_names = {m.name for m in metas}
    meta_map = {m.name: m for m in metas}
    device_ids = _known_device_ids(config)
    enabled = get_enabled_agents(config)

    forks: list[dict] = []
    for meta in metas:
        parsed = parse_fork_name(meta.name, repo_names, device_ids)
        if parsed is None:
            continue
        base_name, dev_id = parsed
        base_dir = SKILLS_DIR / base_name
        fork_dir = SKILLS_DIR / meta.name
        if not base_dir.is_dir() or not fork_dir.is_dir():
            continue

        base_meta = meta_map.get(base_name)
        patterns = collect_preserve_patterns(base_meta.preserve if base_meta else [], base_dir)
        # 列表页直接用指纹字典比对，跳过耗时的 unified_diff 文本计算
        base_fp = compute_dir_fingerprint(base_dir, patterns)
        fork_fp = compute_dir_fingerprint(fork_dir, patterns)
        base_keys = set(base_fp)
        fork_keys = set(fork_fp)
        added = len(fork_keys - base_keys)
        removed = len(base_keys - fork_keys)
        common = base_keys & fork_keys
        modified = sum(1 for k in common if base_fp[k] != fork_fp[k])
        unchanged = len(common) - modified
        summary = {"added": added, "removed": removed, "modified": modified, "unchanged": unchanged}
        identical = added == 0 and removed == 0 and modified == 0

        # 检查本机哪些 Agent 安装了这个副本目录
        installed_agents = []
        for agent_name, agent_conf in enabled.items():
            if resolve_local_skill_path(meta.name, agent_conf.resolved_path()) is not None:
                installed_agents.append(agent_name)

        forks.append({
            "fork_name": meta.name,
            "base_name": base_name,
            "device_id": dev_id,
            "identical_to_base": identical,
            "summary": summary,
            "installed_agents": sorted(installed_agents),
        })

    return forks


def diff_skill_fork(
    fork_name: str,
    config: AppConfig | None = None,
    *,
    full: bool = False,
) -> dict:
    """计算指定副本相对于其主版本的完整文件 diff。"""
    config = config or load_config()
    metas = list_skills()
    repo_names = {m.name for m in metas}
    device_ids = _known_device_ids(config)

    parsed = parse_fork_name(fork_name, repo_names, device_ids)
    if parsed is None:
        raise ValueError(f"'{fork_name}' 不是有效的设备副本（找不到对应主版本）")

    base_name, dev_id = parsed
    base_dir = SKILLS_DIR / base_name
    fork_dir = SKILLS_DIR / fork_name
    if not base_dir.is_dir() or not fork_dir.is_dir():
        raise ValueError(f"主版本或副本目录不存在: {base_name} / {fork_name}")

    base_meta = load_skill_meta(base_name)
    patterns = collect_preserve_patterns(base_meta.preserve if base_meta else [], base_dir)
    diff_data = compute_dir_diff(
        base_dir,
        fork_dir,
        preserve_patterns=patterns,
        label_a=f"main/{base_name}",
        label_b=f"fork/{fork_name}",
        max_diff_lines=None if full else 1000,
    )
    return {
        "fork_name": fork_name,
        "base_name": base_name,
        "device_id": dev_id,
        **diff_data,
    }


def resolve_skill_fork(
    fork_name: str,
    action: str,
    config: AppConfig | None = None,
) -> dict:
    """处理仓库中的设备副本。

    action:
    - "adopt": 用副本的受管文件覆盖主版本（保留主版本 skill.yaml 元数据），并删除副本
    - "discard": 仅删除副本，保留主版本不变
    """
    config = config or load_config()
    metas = list_skills()
    repo_names = {m.name for m in metas}
    device_ids = _known_device_ids(config)

    parsed = parse_fork_name(fork_name, repo_names, device_ids)
    if parsed is None:
        raise ValueError(f"'{fork_name}' 不是有效的设备副本（找不到对应主版本）")

    base_name, dev_id = parsed
    fork_dir = SKILLS_DIR / fork_name
    base_dir = SKILLS_DIR / base_name
    if not fork_dir.is_dir() or not base_dir.is_dir():
        raise ValueError(f"主版本或副本目录不存在: {base_name} / {fork_name}")

    if action == "adopt":
        base_meta = load_skill_meta(base_name)
        copy_managed_to_repo(fork_dir, base_name, preserve=base_meta.preserve if base_meta else [])
        remove_skill(fork_name)
        return {
            "success": True,
            "action": action,
            "fork_name": fork_name,
            "base_name": base_name,
            "device_id": dev_id,
            "message": f"已采纳副本 '{fork_name}' 覆盖主版本 '{base_name}' 并删除副本",
        }

    if action == "discard":
        removed = remove_skill(fork_name)
        if not removed:
            raise ValueError(f"删除副本 '{fork_name}' 失败")
        return {
            "success": True,
            "action": action,
            "fork_name": fork_name,
            "base_name": base_name,
            "device_id": dev_id,
            "message": f"已丢弃副本 '{fork_name}'（保留主版本 '{base_name}'）",
        }

    raise ValueError(f"不支持的副本处理动作 '{action}'（可选: adopt / discard）")
