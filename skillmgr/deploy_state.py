"""本机 Agent 部署基线状态、自动基线认领与目录 Diff 计算。

基线保存在仓库根目录下的 `.skillmgr/deploy-state/<agent>.json`（已被 .gitignore 忽略），
不向 Agent 的 skill 目录写入任何隐藏文件。
"""

from __future__ import annotations

import difflib
import json
import os
import subprocess
import tempfile
import threading
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Literal

from pydantic import BaseModel, Field, ValidationError

from skillmgr.config import ROOT_DIR
from skillmgr.file_rules import (
    META_FILE_NAME,
    cached_file_blob_sha1,
    compute_dir_fingerprint,
    git_blob_sha1,
    is_ignored_relpath,
    is_link_or_junction,
    is_preserved_relpath,
    is_probably_binary,
    iter_managed_files,
    normalize_fingerprint_key,
)

DEPLOY_STATE_DIR = ROOT_DIR / ".skillmgr" / "deploy-state"
_STATE_LOCK = threading.RLock()

# 视为"在 Agent 上已存在"的状态集合（区别于 missing）
INSTALLED_STATUSES: frozenset[str] = frozenset({
    "installed",
    "outdated",
    "modified",
    "conflict",
    "unadopted",
    "ignored",
})

# 需要人工确认/处理的状态集合
NEEDS_REVIEW_STATUSES: frozenset[str] = frozenset({
    "modified",
    "conflict",
    "unadopted",
})


class SkillDeployBaseline(BaseModel):
    """单个 Agent 上单个 skill 的部署基线记录。"""

    status: Literal["managed", "ignored"] = "managed"
    baseline_commit: str | None = None
    baseline_files: dict[str, str] = Field(default_factory=dict)
    adopted_from: str = "deploy"
    updated_at: str = Field(default_factory=lambda: datetime.now().astimezone().isoformat())


class AgentDeployState(BaseModel):
    """单个 Agent 的所有 skill 基线状态文件结构。"""

    version: int = 1
    agent: str
    skills: dict[str, SkillDeployBaseline] = Field(default_factory=dict)
    scan_ignored: list[str] = Field(default_factory=list)


def _state_path(agent_name: str, state_dir: Path | None = None) -> Path:
    base = state_dir or DEPLOY_STATE_DIR
    return base / f"{agent_name}.json"


def load_agent_state(
    agent_name: str,
    state_dir: Path | None = None,
) -> AgentDeployState:
    """加载指定 Agent 的基线状态；文件不存在或损坏时返回空状态。"""
    path = _state_path(agent_name, state_dir)
    with _STATE_LOCK:
        if not path.exists():
            return AgentDeployState(agent=agent_name)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            return AgentDeployState.model_validate(payload)
        except (OSError, json.JSONDecodeError, ValidationError, TypeError, ValueError):
            return AgentDeployState(agent=agent_name)


def save_agent_state(
    state: AgentDeployState,
    state_dir: Path | None = None,
) -> None:
    """原子写入指定 Agent 的基线状态文件。"""
    target = _state_path(state.agent, state_dir)
    temp_path: Path | None = None
    with _STATE_LOCK:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                dir=target.parent,
                prefix=f"deploy-state-{state.agent}-",
                suffix=".tmp",
            )
            temp_path = Path(temp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(state.model_dump(), handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, target)
            temp_path = None
        finally:
            if temp_path is not None and temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass


def record_deploy_baseline(
    agent_name: str,
    skill_name: str,
    baseline_files: dict[str, str],
    baseline_commit: str | None = None,
    adopted_from: str = "deploy",
    state_dir: Path | None = None,
) -> SkillDeployBaseline:
    """写入或更新单个 skill 的 managed 基线。"""
    with _STATE_LOCK:
        state = load_agent_state(agent_name, state_dir)
        entry = SkillDeployBaseline(
            status="managed",
            baseline_commit=baseline_commit,
            baseline_files=dict(baseline_files),
            adopted_from=adopted_from,
            updated_at=datetime.now().astimezone().isoformat(),
        )
        state.skills[skill_name] = entry
        save_agent_state(state, state_dir)
        return entry


def set_skill_ignored(
    agent_name: str,
    skill_name: str,
    ignored: bool = True,
    state_dir: Path | None = None,
) -> None:
    """标记或取消标记某 Agent 上的 skill 为『暂不管理』。"""
    with _STATE_LOCK:
        state = load_agent_state(agent_name, state_dir)
        if ignored:
            existing = state.skills.get(skill_name)
            state.skills[skill_name] = SkillDeployBaseline(
                status="ignored",
                baseline_commit=existing.baseline_commit if existing else None,
                baseline_files=existing.baseline_files if existing else {},
                adopted_from="manual_ignore",
                updated_at=datetime.now().astimezone().isoformat(),
            )
        else:
            state.skills.pop(skill_name, None)
        save_agent_state(state, state_dir)


def remove_deploy_baseline(
    agent_name: str,
    skill_name: str,
    state_dir: Path | None = None,
) -> None:
    """卸载 skill 时清理对应基线记录。"""
    with _STATE_LOCK:
        state = load_agent_state(agent_name, state_dir)
        if skill_name in state.skills:
            del state.skills[skill_name]
            save_agent_state(state, state_dir)


def set_scan_ignored(
    agent_name: str,
    skill_name: str,
    ignored: bool = True,
    state_dir: Path | None = None,
) -> None:
    """按具体 Agent + skill 设置或取消『扫描忽略（不提示导入中心仓库）』。"""
    with _STATE_LOCK:
        state = load_agent_state(agent_name, state_dir)
        current = set(state.scan_ignored)
        if ignored:
            current.add(skill_name)
        else:
            current.discard(skill_name)
        state.scan_ignored = sorted(current)
        save_agent_state(state, state_dir)


# ---------------------------------------------------------------------------
# Git 历史指纹匹配（用于旧版已安装 skill 的自动基线认领）
# ---------------------------------------------------------------------------

def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def get_repo_head(repo_path: Path | None = None) -> str | None:
    """获取仓库当前 HEAD commit SHA，非 Git 仓库或无提交时返回 None。"""
    repo = (repo_path or ROOT_DIR).resolve()
    result = _run_git(repo, "rev-parse", "HEAD")
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


@lru_cache(maxsize=512)
def _cached_skill_history_fingerprints(
    repo_str: str,
    head: str,
    skill_name: str,
    preserve_patterns: tuple[str, ...],
) -> tuple[tuple[str, tuple[tuple[str, str], ...]], ...]:
    """查询 `skills/<skill_name>` 每次 Git 历史提交时的受管文件指纹（按 HEAD 缓存）。"""
    del head  # 参与缓存键，新提交时自动失效
    repo = Path(repo_str)
    log_res = _run_git(repo, "log", "--format=%H", "--", f"skills/{skill_name}")
    if log_res.returncode != 0 or not log_res.stdout.strip():
        return ()

    commits = [line.strip() for line in log_res.stdout.splitlines() if line.strip()]
    prefix = f"skills/{skill_name}/"
    history: list[tuple[str, tuple[tuple[str, str], ...]]] = []

    for commit_sha in commits:
        tree_res = _run_git(repo, "ls-tree", "-r", "-z", commit_sha, "--", prefix)
        if tree_res.returncode != 0:
            continue
        fp: dict[str, str] = {}
        for entry in tree_res.stdout.split("\0"):
            if "\t" not in entry:
                continue
            meta, full_path = entry.split("\t", 1)
            if not full_path.startswith(prefix):
                continue
            rel_posix = full_path[len(prefix):]
            if not rel_posix or is_ignored_relpath(rel_posix):
                continue
            if "/" not in rel_posix and rel_posix.lower() == META_FILE_NAME:
                continue
            if is_preserved_relpath(rel_posix, preserve_patterns):
                continue
            parts = meta.split()
            if len(parts) < 3 or parts[1] != "blob":
                continue
            key = normalize_fingerprint_key(rel_posix)
            fp[key] = parts[2]
        if fp:
            history.append((commit_sha, tuple(sorted(fp.items()))))

    return tuple(history)


def find_matching_history_commit(
    skill_name: str,
    local_fp: dict[str, str],
    preserve_patterns: tuple[str, ...] = (),
    repo_path: Path | None = None,
    repo_head: str | None = None,
) -> tuple[str, dict[str, str]] | None:
    """在 `skills/<skill_name>` 的 Git 提交历史中寻找与 local_fp 完全匹配的提交。"""
    if not local_fp:
        return None
    repo = (repo_path or ROOT_DIR).resolve()
    head = repo_head if repo_head is not None else get_repo_head(repo)
    if head is None:
        return None
    target_items = tuple(sorted(local_fp.items()))
    history = _cached_skill_history_fingerprints(
        str(repo),
        head,
        skill_name,
        tuple(preserve_patterns),
    )
    for commit_sha, fp_items in history:
        if fp_items == target_items:
            return commit_sha, dict(fp_items)
    return None


# ---------------------------------------------------------------------------
# 同步状态判定（含自动基线认领）
# ---------------------------------------------------------------------------

def resolve_local_skill_path(
    skill_name: str,
    target_dir: Path,
    skill_file_ext: str = ".md",
) -> Path | None:
    """解析某 Agent 目录下 skill 实际安装位置（子目录优先，其次扁平文件）。"""
    skill_dir = target_dir / skill_name
    if skill_dir.is_dir() and ((skill_dir / "SKILL.md").exists() or (skill_dir / "skill.md").exists()):
        return skill_dir
    flat_file = target_dir / f"{skill_name}{skill_file_ext}"
    if flat_file.is_file():
        return flat_file
    return None


def evaluate_skill_status(
    skill_name: str,
    repo_skill_dir: Path,
    local_path: Path | None,
    state: AgentDeployState,
    *,
    preserve_patterns: tuple[str, ...] = (),
    repo_fp: dict[str, str] | None = None,
    auto_adopt: bool = True,
    repo_path: Path | None = None,
    repo_head: str | None = None,
) -> tuple[str, SkillDeployBaseline | None, bool]:
    """计算单个 (skill, agent) 的精确同步状态。

    Returns:
        (status, baseline, state_mutated)
        status ∈ {missing, ignored, installed, outdated, modified, conflict, unadopted}
    """
    existing = state.skills.get(skill_name)
    if local_path is None or not local_path.exists():
        return "missing", existing, False

    if existing is not None and existing.status == "ignored":
        return "ignored", existing, False

    if repo_fp is None:
        repo_fp = compute_dir_fingerprint(repo_skill_dir, preserve_patterns)
    local_fp = compute_dir_fingerprint(local_path, preserve_patterns)

    # 若仓库中某相对路径（如 Unix symlink 文本占位文件）在本地 Agent 端已被建成目录联接/符号链接，
    # 比对时从 repo_fp 中排除该键，避免部署后永久死循环显示 outdated
    effective_repo_fp = repo_fp
    if local_path.is_dir():
        masked = [k for k in repo_fp if k not in local_fp and is_link_or_junction(local_path / k)]
        if masked:
            masked_set = set(masked)
            effective_repo_fp = {k: v for k, v in repo_fp.items() if k not in masked_set}

    now = datetime.now().astimezone().isoformat()

    # 已有基线（已纳管）
    if existing is not None and existing.baseline_files:
        # 用当前忽略/保护规则对齐旧基线键集，避免仓库新增 .gitignore 或 preserve 规则时误判为冲突
        effective_base = {
            k: v
            for k, v in existing.baseline_files.items()
            if not is_ignored_relpath(k) and not is_preserved_relpath(k, preserve_patterns)
            and not (local_path.is_dir() and k not in local_fp and is_link_or_junction(local_path / k))
        }
        if local_fp == effective_repo_fp:
            mutated = False
            if existing.baseline_files != effective_repo_fp:
                head = repo_head if repo_head is not None else get_repo_head(repo_path)
                existing.baseline_files = dict(effective_repo_fp)
                existing.baseline_commit = head
                existing.updated_at = now
                mutated = True
            return "installed", existing, mutated

        if local_fp == effective_base:
            return "outdated", existing, False

        if effective_repo_fp == effective_base:
            return "modified", existing, False

        return "conflict", existing, False

    # 无基线（历史遗留）→ 自动基线认领
    if local_fp == effective_repo_fp:
        if auto_adopt:
            head = repo_head if repo_head is not None else get_repo_head(repo_path)
            entry = SkillDeployBaseline(
                status="managed",
                baseline_commit=head,
                baseline_files=dict(effective_repo_fp),
                adopted_from="auto_current",
                updated_at=now,
            )
            state.skills[skill_name] = entry
            return "installed", entry, True
        return "installed", None, False

    matched = find_matching_history_commit(
        skill_name,
        local_fp,
        preserve_patterns=preserve_patterns,
        repo_path=repo_path,
        repo_head=repo_head,
    )
    if matched is not None:
        commit_sha, hist_fp = matched
        if auto_adopt:
            entry = SkillDeployBaseline(
                status="managed",
                baseline_commit=commit_sha,
                baseline_files=hist_fp,
                adopted_from="auto_history",
                updated_at=now,
            )
            state.skills[skill_name] = entry
            return "outdated", entry, True
        return "outdated", None, False

    # 无法与当前仓库或任何历史版本匹配 → 不写基线，交由用户确认
    return "unadopted", None, False


# ---------------------------------------------------------------------------
# 目录 Diff 计算（供仓库 vs Agent、主版本 vs 副本 复用）
# ---------------------------------------------------------------------------

def _collect_managed_files(
    path: Path,
    preserve_patterns: Iterable[str] = (),
) -> dict[str, Path]:
    """收集目录（或扁平 .md 文件）中所有受管文件的 {norm_key: Path} 映射（os.walk 剪枝）。"""
    if path.is_file():
        return {"SKILL.md": path}
    if not path.is_dir():
        return {}

    files: dict[str, Path] = {}
    for rel_posix, item in iter_managed_files(path, preserve_patterns, skip_top_meta=True):
        key = normalize_fingerprint_key(rel_posix)
        files[key] = item
    return files


def compute_dir_diff(
    dir_a: Path,
    dir_b: Path,
    *,
    preserve_patterns: Iterable[str] = (),
    label_a: str = "repo",
    label_b: str = "local",
    max_diff_lines: int | None = 1000,
) -> dict:
    """计算两个 skill 目录/文件之间的受管文件差异。

    约定：以 A 为基准，B 相对于 A 的变化为 added / removed / modified。
    """
    files_a = _collect_managed_files(dir_a, preserve_patterns)
    files_b = _collect_managed_files(dir_b, preserve_patterns)
    if dir_b.is_dir():
        files_a = {k: p for k, p in files_a.items() if k in files_b or not is_link_or_junction(dir_b / k)}

    added = 0
    removed = 0
    modified = 0
    unchanged = 0
    diff_entries: list[dict] = []

    for key in sorted(set(files_a) | set(files_b)):
        path_a = files_a.get(key)
        path_b = files_b.get(key)

        if path_a is None and path_b is not None:
            added += 1
            data_b = path_b.read_bytes()
            is_bin = is_probably_binary(data_b)
            diff_text, truncated = _format_unified_diff(
                [],
                [] if is_bin else _decode_lines(data_b),
                f"{label_a}/{key}",
                f"{label_b}/{key}",
                max_diff_lines,
                is_binary=is_bin,
            )
            diff_entries.append({
                "path": key,
                "change_type": "added",
                "is_binary": is_bin,
                "truncated": truncated,
                "diff": diff_text,
                "size_a": None,
                "size_b": len(data_b),
            })
        elif path_a is not None and path_b is None:
            removed += 1
            data_a = path_a.read_bytes()
            is_bin = is_probably_binary(data_a)
            diff_text, truncated = _format_unified_diff(
                [] if is_bin else _decode_lines(data_a),
                [],
                f"{label_a}/{key}",
                f"{label_b}/{key}",
                max_diff_lines,
                is_binary=is_bin,
            )
            diff_entries.append({
                "path": key,
                "change_type": "removed",
                "is_binary": is_bin,
                "truncated": truncated,
                "diff": diff_text,
                "size_a": len(data_a),
                "size_b": None,
            })
        elif path_a is not None and path_b is not None:
            if cached_file_blob_sha1(path_a) == cached_file_blob_sha1(path_b):
                unchanged += 1
                continue
            data_a = path_a.read_bytes()
            data_b = path_b.read_bytes()
            modified += 1
            is_bin = is_probably_binary(data_a) or is_probably_binary(data_b)
            diff_text, truncated = _format_unified_diff(
                [] if is_bin else _decode_lines(data_a),
                [] if is_bin else _decode_lines(data_b),
                f"{label_a}/{key}",
                f"{label_b}/{key}",
                max_diff_lines,
                is_binary=is_bin,
            )
            diff_entries.append({
                "path": key,
                "change_type": "modified",
                "is_binary": is_bin,
                "truncated": truncated,
                "diff": diff_text,
                "size_a": len(data_a),
                "size_b": len(data_b),
            })

    return {
        "identical": len(diff_entries) == 0,
        "summary": {
            "added": added,
            "removed": removed,
            "modified": modified,
            "unchanged": unchanged,
        },
        "files": diff_entries,
    }


def _decode_lines(data: bytes) -> list[str]:
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    return text.splitlines(keepends=True)


def _format_unified_diff(
    lines_a: list[str],
    lines_b: list[str],
    fromfile: str,
    tofile: str,
    max_lines: int | None,
    *,
    is_binary: bool = False,
) -> tuple[str, bool]:
    if is_binary:
        return "（二进制文件，内容不同）", False
    raw = list(difflib.unified_diff(lines_a, lines_b, fromfile=fromfile, tofile=tofile, n=3))
    if max_lines is not None and max_lines > 0 and len(raw) > max_lines:
        trimmed = raw[:max_lines]
        trimmed.append(f"\n...（已截断，共 {len(raw)} 行，仅显示前 {max_lines} 行，可点击上方「加载完整内容」查看全部）\n")
        return "".join(trimmed), True
    return "".join(raw), False
