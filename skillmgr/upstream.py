"""上游更新源引擎：检查 Git 上游更新、浅克隆裁剪预览 Diff、安全应用到中心仓库。

原则：
- `skill.yaml` 中的 `source` 完全可选；未配置或 `type: manual` 视为本地维护。
- 检查阶段按 `(url, ref)` 去重并发调用 `git ls-remote`，不修改任何本地文件。
- 更新阶段先浅克隆到临时目录并按 `source.exclude` 裁剪，再展示左右对比 Diff，确认后写入中心仓库并保留原有 `skill.yaml` 元数据。
- 最近一次检查结果缓存于本机 `.skillmgr/upstream-cache.json`（已被 .gitignore 忽略）。
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Iterable

from skillmgr.config import ROOT_DIR, SKILLS_DIR
from skillmgr.deploy_state import compute_dir_diff
from skillmgr.file_rules import (
    collect_preserve_patterns,
    is_ignored_part,
    is_preserved_relpath,
    is_private_env_name,
    iter_managed_files,
)
from skillmgr.models import SkillSource
from skillmgr.registry import list_skills, load_skill, load_skill_meta, save_skill
from skillmgr.sync import copy_managed_to_repo

UPSTREAM_CACHE_FILE = ROOT_DIR / ".skillmgr" / "upstream-cache.json"
_CACHE_LOCK = threading.RLock()
_GIT_TIMEOUT_CHECK = 25
_GIT_TIMEOUT_CLONE = 120


# ---------------------------------------------------------------------------
# 本机上游检查缓存
# ---------------------------------------------------------------------------

def load_upstream_cache(cache_file: Path | None = None) -> dict[str, dict]:
    """读取本机缓存的上游检查结果 {skill_name: check_result}。"""
    path = cache_file or UPSTREAM_CACHE_FILE
    with _CACHE_LOCK:
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("skills"), dict):
                return dict(data["skills"])
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass
        return {}


def save_upstream_cache(entries: dict[str, dict], cache_file: Path | None = None) -> None:
    """原子合并写入上游检查结果缓存。"""
    path = cache_file or UPSTREAM_CACHE_FILE
    temp_path: Path | None = None
    with _CACHE_LOCK:
        existing = load_upstream_cache(path)
        existing.update(entries)
        payload = {
            "version": 1,
            "updated_at": datetime.now().astimezone().isoformat(),
            "skills": existing,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                dir=path.parent,
                prefix="upstream-cache-",
                suffix=".tmp",
            )
            temp_path = Path(temp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
            temp_path = None
        finally:
            if temp_path is not None and temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass


def remove_upstream_cache_entry(skill_name: str, cache_file: Path | None = None) -> None:
    """移除单个 skill 的上游检查缓存（例如修改或清除 source 后）。"""
    path = cache_file or UPSTREAM_CACHE_FILE
    with _CACHE_LOCK:
        existing = load_upstream_cache(path)
        if skill_name in existing:
            del existing[skill_name]
            temp_path: Path | None = None
            payload = {
                "version": 1,
                "updated_at": datetime.now().astimezone().isoformat(),
                "skills": existing,
            }
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                fd, temp_name = tempfile.mkstemp(
                    dir=path.parent,
                    prefix="upstream-cache-",
                    suffix=".tmp",
                )
                temp_path = Path(temp_name)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, ensure_ascii=False, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_path, path)
                temp_path = None
            finally:
                if temp_path is not None and temp_path.exists():
                    try:
                        temp_path.unlink()
                    except OSError:
                        pass


# ---------------------------------------------------------------------------
# Git 命令与裁剪辅助
# ---------------------------------------------------------------------------

def _sanitize_error(text: str) -> str:
    """脱敏可能包含 token/密码的 Git 错误输出。"""
    cleaned = re.sub(r"(https?://)([^/@\s]+)@", r"\1***@", text or "")
    return cleaned.strip()[:400]


def _run_git(
    args: list[str],
    *,
    cwd: Path | None = None,
    timeout: int = _GIT_TIMEOUT_CHECK,
) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )


def _ls_remote_commit(url: str, ref: str) -> tuple[str | None, str | None]:
    """查询远端 Git 仓库指定分支/tag/HEAD 的最新 commit SHA。

    Returns:
        (commit_sha, error_message)
    """
    target_ref = (ref or "HEAD").strip()
    candidates = [target_ref]
    if target_ref not in ("HEAD", "") and not target_ref.startswith("refs/"):
        candidates = [f"refs/heads/{target_ref}", f"refs/tags/{target_ref}", target_ref]

    try:
        res = _run_git(["ls-remote", url, *candidates], timeout=_GIT_TIMEOUT_CHECK)
    except subprocess.TimeoutExpired:
        return None, f"连接超时（>{_GIT_TIMEOUT_CHECK}s）"
    except OSError as exc:
        return None, f"git 执行失败: {exc}"

    if res.returncode != 0:
        return None, _sanitize_error(res.stderr or res.stdout) or f"git ls-remote 失败 (exit {res.returncode})"

    # 按顺序优先匹配 heads / tags / 精确 ref
    ref_map: dict[str, str] = {}
    first_sha: str | None = None
    for line in res.stdout.splitlines():
        parts = line.strip().split("\t")
        if len(parts) == 2 and parts[0]:
            sha, rname = parts[0].strip(), parts[1].strip()
            if first_sha is None:
                first_sha = sha
            ref_map[rname] = sha

    for cand in candidates:
        if cand in ref_map:
            return ref_map[cand], None
    if first_sha:
        return first_sha, None

    # 如果指定 ref（例如 main）不存在，尝试回退查询 HEAD 以给出更明确提示
    if target_ref != "HEAD":
        try:
            head_res = _run_git(["ls-remote", url, "HEAD"], timeout=_GIT_TIMEOUT_CHECK)
            if head_res.returncode == 0 and head_res.stdout.strip():
                return None, f"远端未找到分支/标签 '{target_ref}'（仓库存在，请检查 ref 配置）"
        except Exception:
            pass
    return None, f"远端未返回 '{target_ref}' 的引用"


def _matches_exclude(rel_posix: str, patterns: Iterable[str]) -> bool:
    """判断相对路径是否命中 source.exclude 列表（支持前导 `/` 仅锚定根目录）。"""
    norm_rel = rel_posix.strip("/")
    parts = norm_rel.split("/")
    for raw_pat in patterns:
        raw = raw_pat.strip().rstrip("/")
        if not raw:
            continue
        anchored = raw.startswith("/")
        pat = raw.strip("/")
        if not pat:
            continue
        if not anchored and "/" not in pat:
            if any(fnmatch.fnmatch(p, pat) for p in parts):
                return True
        else:
            if fnmatch.fnmatch(norm_rel, pat) or norm_rel.startswith(pat + "/") or fnmatch.fnmatch(norm_rel, pat + "/*"):
                return True
    return False


def _stage_upstream_source(source: SkillSource, work_root: Path) -> tuple[Path, str, str, str]:
    """浅克隆上游仓库并按 source.exclude 裁剪到干净的暂存目录。

    Returns:
        (staged_dir, remote_commit, commit_subject, commit_date)
    """
    if source.type != "git" or not source.url.strip():
        raise ValueError("该 skill 未配置有效的 Git 上游源")

    clone_dir = work_root / "clone"
    staged_dir = work_root / "staged"
    staged_dir.mkdir(parents=True, exist_ok=True)

    url = source.url.strip()
    ref = (source.ref or "").strip()
    subdir = (source.subdir or "").strip().strip("/")

    # 优先 sparse-checkout 节省 monorepo 带宽；不支持时自动降级为常规浅克隆
    cloned = False
    if subdir:
        cmd = ["clone", "--depth", "1", "--filter=blob:none", "--sparse"]
        if ref and ref != "HEAD":
            cmd += ["--branch", ref]
        cmd += [url, str(clone_dir)]
        try:
            res = _run_git(cmd, timeout=_GIT_TIMEOUT_CLONE)
            if res.returncode == 0:
                sp = _run_git(["sparse-checkout", "set", "--no-cone", f"/{subdir}/", f"/{subdir}"], cwd=clone_dir, timeout=_GIT_TIMEOUT_CLONE)
                if sp.returncode != 0:
                    _run_git(["sparse-checkout", "set", subdir], cwd=clone_dir, timeout=_GIT_TIMEOUT_CLONE)
                cloned = True
        except subprocess.TimeoutExpired:
            raise ValueError(f"拉取上游超时（>{_GIT_TIMEOUT_CLONE}s）")
        if not cloned and clone_dir.exists():
            shutil.rmtree(clone_dir, ignore_errors=True)

    if not cloned:
        cmd = ["clone", "--depth", "1"]
        if ref and ref != "HEAD":
            cmd += ["--branch", ref]
        cmd += [url, str(clone_dir)]
        try:
            res = _run_git(cmd, timeout=_GIT_TIMEOUT_CLONE)
        except subprocess.TimeoutExpired:
            raise ValueError(f"拉取上游超时（>{_GIT_TIMEOUT_CLONE}s）")
        if res.returncode != 0:
            raise ValueError(f"拉取上游失败: {_sanitize_error(res.stderr or res.stdout)}")

    # 读取 commit 元信息
    info_res = _run_git(["log", "-1", "--format=%H\t%cI\t%s"], cwd=clone_dir, timeout=_GIT_TIMEOUT_CHECK)
    remote_commit = ""
    commit_date = ""
    commit_subject = ""
    if info_res.returncode == 0 and info_res.stdout.strip():
        parts = info_res.stdout.strip().split("\t", 2)
        remote_commit = parts[0] if len(parts) > 0 else ""
        commit_date = parts[1] if len(parts) > 1 else ""
        commit_subject = parts[2] if len(parts) > 2 else ""

    src_root = (clone_dir / subdir) if subdir else clone_dir
    if not src_root.is_dir():
        raise ValueError(f"上游仓库中不存在子目录 '{subdir}'")

    # 按噪音规则 + source.exclude 裁剪拷贝到 staged_dir
    exclude_patterns = tuple(source.exclude or ())
    for rel_posix, item in iter_managed_files(src_root, (), skip_top_meta=True):
        if _matches_exclude(rel_posix, exclude_patterns):
            continue
        dst = staged_dir / Path(rel_posix)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dst)

    return staged_dir, remote_commit, commit_subject, commit_date


# ---------------------------------------------------------------------------
# 公开 API：检查、预览、应用、固定 commit、编辑 source
# ---------------------------------------------------------------------------

def _build_check_result(
    skill_name: str,
    source: SkillSource | None,
    remote_commit: str | None = None,
    error: str | None = None,
) -> dict:
    now = datetime.now().astimezone().isoformat()
    if source is None or source.type == "manual":
        return {
            "skill_name": skill_name,
            "type": "manual",
            "status": "manual",
            "message": "本地维护（未配置上游源）",
            "checked_at": now,
        }
    if source.type in ("clawhub", "skillhub"):
        return {
            "skill_name": skill_name,
            "type": source.type,
            "slug": source.slug,
            "version": source.version,
            "status": "hub_only",
            "message": f"来源于 {source.type}（{source.slug or skill_name}）",
            "checked_at": now,
        }
    if source.type != "git" or not source.url.strip():
        return {
            "skill_name": skill_name,
            "type": source.type,
            "status": "error",
            "message": "未配置有效的 Git URL",
            "checked_at": now,
        }
    if error:
        return {
            "skill_name": skill_name,
            "type": "git",
            "url": source.url,
            "ref": source.ref,
            "subdir": source.subdir,
            "local_commit": source.commit or None,
            "remote_commit": None,
            "status": "error",
            "message": error,
            "checked_at": now,
        }

    local_commit = (source.commit or "").strip()
    if not local_commit:
        return {
            "skill_name": skill_name,
            "type": "git",
            "url": source.url,
            "ref": source.ref,
            "subdir": source.subdir,
            "local_commit": None,
            "remote_commit": remote_commit,
            "status": "untracked_commit",
            "message": f"已连上上游（最新 {(remote_commit or '')[:8]}），尚未记录本地基线 commit",
            "checked_at": now,
        }

    if remote_commit and (remote_commit.startswith(local_commit) or local_commit.startswith(remote_commit)):
        return {
            "skill_name": skill_name,
            "type": "git",
            "url": source.url,
            "ref": source.ref,
            "subdir": source.subdir,
            "local_commit": local_commit,
            "remote_commit": remote_commit,
            "status": "up_to_date",
            "message": f"已是上游最新 ({remote_commit[:8]})",
            "checked_at": now,
        }

    return {
        "skill_name": skill_name,
        "type": "git",
        "url": source.url,
        "ref": source.ref,
        "subdir": source.subdir,
        "local_commit": local_commit,
        "remote_commit": remote_commit,
        "status": "update_available",
        "message": f"上游有新提交：{local_commit[:8]} → {(remote_commit or '')[:8]}",
        "checked_at": now,
    }


def check_upstreams(
    skill_names: list[str] | None = None,
    *,
    max_workers: int = 8,
    cache_file: Path | None = None,
) -> dict:
    """并发检查指定（或全部）skill 的上游更新，按 (url, ref) 去重减少网络请求。"""
    all_metas = list_skills()
    if skill_names:
        wanted = set(skill_names)
        metas = [m for m in all_metas if m.name in wanted]
        missing = sorted(wanted - {m.name for m in metas})
        if missing:
            raise ValueError(f"Skill 不存在于中心仓库: {', '.join(missing)}")
    else:
        metas = all_metas

    # 收集需要联网查询的唯一 (url, ref)
    git_targets: dict[tuple[str, str], list[str]] = {}
    for meta in metas:
        src = meta.source
        if src and src.type == "git" and src.url.strip():
            key = (src.url.strip(), (src.ref or "HEAD").strip())
            git_targets.setdefault(key, []).append(meta.name)

    remote_results: dict[tuple[str, str], tuple[str | None, str | None]] = {}
    if git_targets:
        workers = min(max_workers, len(git_targets))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            future_map = {
                pool.submit(_ls_remote_commit, url, ref): (url, ref)
                for (url, ref) in git_targets
            }
            for fut in as_completed(future_map):
                key = future_map[fut]
                try:
                    remote_results[key] = fut.result()
                except Exception as exc:
                    remote_results[key] = (None, str(exc))

    results: dict[str, dict] = {}
    for meta in metas:
        src = meta.source
        if src and src.type == "git" and src.url.strip():
            key = (src.url.strip(), (src.ref or "HEAD").strip())
            sha, err = remote_results.get(key, (None, "未获取远端状态"))
            results[meta.name] = _build_check_result(meta.name, src, remote_commit=sha, error=err)
        else:
            results[meta.name] = _build_check_result(meta.name, src)

    # 仅持久化有配置上游的 skill 检查结果（manual 不占缓存）
    cacheable = {k: v for k, v in results.items() if v.get("type") != "manual"}
    if cacheable:
        save_upstream_cache(cacheable, cache_file=cache_file)

    counts = {
        "total": len(results),
        "git_configured": sum(1 for v in results.values() if v["type"] == "git"),
        "update_available": sum(1 for v in results.values() if v["status"] == "update_available"),
        "up_to_date": sum(1 for v in results.values() if v["status"] == "up_to_date"),
        "untracked_commit": sum(1 for v in results.values() if v["status"] == "untracked_commit"),
        "hub_only": sum(1 for v in results.values() if v["status"] == "hub_only"),
        "manual": sum(1 for v in results.values() if v["status"] == "manual"),
        "error": sum(1 for v in results.values() if v["status"] == "error"),
    }
    return {"results": results, "summary": counts}


def preview_upstream_update(
    skill_name: str,
    *,
    full: bool = False,
) -> dict:
    """浅克隆上游仓库、按 exclude 裁剪后，与中心仓库当前版本生成左右对比 Diff（不修改仓库）。"""
    meta = load_skill_meta(skill_name)
    repo_dir = SKILLS_DIR / skill_name
    if meta is None or not repo_dir.is_dir():
        raise ValueError(f"Skill '{skill_name}' 不存在于中心仓库")
    if meta.source is None or meta.source.type != "git" or not meta.source.url.strip():
        raise ValueError(f"Skill '{skill_name}' 未配置 Git 上游更新源")

    patterns = collect_preserve_patterns(meta.preserve, repo_dir)
    with tempfile.TemporaryDirectory(prefix="skillmgr-upstream-") as tmp:
        staged_dir, remote_commit, commit_subject, commit_date = _stage_upstream_source(
            meta.source, Path(tmp)
        )
        diff_data = compute_dir_diff(
            repo_dir,
            staged_dir,
            preserve_patterns=patterns,
            label_a=f"repo/{skill_name}",
            label_b=f"upstream/{skill_name}",
            max_diff_lines=None if full else 1000,
        )

    return {
        "skill_name": skill_name,
        "url": meta.source.url,
        "ref": meta.source.ref,
        "subdir": meta.source.subdir,
        "local_commit": meta.source.commit or None,
        "remote_commit": remote_commit or None,
        "commit_subject": commit_subject,
        "commit_date": commit_date,
        **diff_data,
    }


def apply_upstream_update(
    skill_name: str,
    *,
    cache_file: Path | None = None,
) -> dict:
    """拉取上游最新版本并按 exclude 裁剪后写入中心仓库，同时更新 source.commit（保留 skill.yaml 分类/描述/标签）。"""
    meta = load_skill_meta(skill_name)
    repo_dir = SKILLS_DIR / skill_name
    if meta is None or not repo_dir.is_dir():
        raise ValueError(f"Skill '{skill_name}' 不存在于中心仓库")
    if meta.source is None or meta.source.type != "git" or not meta.source.url.strip():
        raise ValueError(f"Skill '{skill_name}' 未配置 Git 上游更新源")

    with tempfile.TemporaryDirectory(prefix="skillmgr-upstream-") as tmp:
        staged_dir, remote_commit, commit_subject, _ = _stage_upstream_source(
            meta.source, Path(tmp)
        )
        copy_managed_to_repo(staged_dir, skill_name, preserve=meta.preserve)

    # 更新 skill.yaml 中的 source.commit（copy_managed_to_repo 已刷新 updated）
    skill = load_skill(skill_name)
    if skill is not None and skill.meta.source is not None and remote_commit:
        skill.meta.source.commit = remote_commit
        save_skill(skill)

    # 刷新本机上游检查缓存为最新
    updated_meta = load_skill_meta(skill_name)
    if updated_meta and updated_meta.source:
        entry = _build_check_result(skill_name, updated_meta.source, remote_commit=remote_commit)
        save_upstream_cache({skill_name: entry}, cache_file=cache_file)

    return {
        "success": True,
        "skill_name": skill_name,
        "remote_commit": remote_commit,
        "commit_subject": commit_subject,
        "message": f"已将 '{skill_name}' 更新至上游 {remote_commit[:8]}（可再通过 Agent 视图一键分发到本机 Agent）",
    }


def pin_upstream_commit(
    skill_name: str,
    commit: str | None = None,
    *,
    cache_file: Path | None = None,
) -> dict:
    """仅更新 skill.yaml 中记录的 source.commit（不改 skill 文件，适用于 monorepo 无关改动或首次对齐）。"""
    skill = load_skill(skill_name)
    if skill is None:
        raise ValueError(f"Skill '{skill_name}' 不存在于中心仓库")
    src = skill.meta.source
    if src is None or src.type != "git" or not src.url.strip():
        raise ValueError(f"Skill '{skill_name}' 未配置 Git 上游更新源")

    target_commit = (commit or "").strip()
    if not target_commit:
        sha, err = _ls_remote_commit(src.url.strip(), src.ref)
        if err or not sha:
            raise ValueError(f"获取远端 commit 失败: {err or '未知错误'}")
        target_commit = sha

    src.commit = target_commit
    save_skill(skill)

    entry = _build_check_result(skill_name, src, remote_commit=target_commit)
    save_upstream_cache({skill_name: entry}, cache_file=cache_file)

    return {
        "success": True,
        "skill_name": skill_name,
        "commit": target_commit,
        "message": f"已将 '{skill_name}' 的上游基线 commit 对齐为 {target_commit[:8]}",
    }


def update_skill_source(
    skill_name: str,
    source: SkillSource | None,
    *,
    cache_file: Path | None = None,
) -> dict:
    """设置、修改或清空单个 skill 的 source 配置。"""
    skill = load_skill(skill_name)
    if skill is None:
        raise ValueError(f"Skill '{skill_name}' 不存在于中心仓库")

    if source is None or source.type == "manual":
        skill.meta.source = None
        save_skill(skill)
        remove_upstream_cache_entry(skill_name, cache_file=cache_file)
        return {
            "success": True,
            "skill_name": skill_name,
            "source": None,
            "message": f"已将 '{skill_name}' 设为本地维护（无上游源）",
        }

    skill.meta.source = source
    save_skill(skill)
    remove_upstream_cache_entry(skill_name, cache_file=cache_file)
    return {
        "success": True,
        "skill_name": skill_name,
        "source": source.compact_dump(),
        "message": f"已更新 '{skill_name}' 的上游更新源配置",
    }
