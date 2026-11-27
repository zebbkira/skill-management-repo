"""从 Git 历史批量计算 Skill 的最后提交时间。"""

from __future__ import annotations

import subprocess
from functools import lru_cache
from pathlib import Path

from skillmgr.config import ROOT_DIR

_COMMIT_MARKER = "__SKILLMGR_COMMIT__"


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _read_head(repo: Path) -> str | None:
    result = _run_git(repo, "rev-parse", "HEAD")
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def _scan_history(repo: Path) -> dict[str, str]:
    result = _run_git(
        repo,
        "-c",
        "core.quotePath=false",
        "log",
        f"--format={_COMMIT_MARKER}%cI",
        "--name-only",
        "--",
        "skills",
    )
    if result.returncode != 0:
        return {}

    updates: dict[str, str] = {}
    current_time: str | None = None
    for raw_line in result.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(_COMMIT_MARKER):
            current_time = line[len(_COMMIT_MARKER):]
            continue
        if current_time is None:
            continue

        normalized = line.replace("\\", "/")
        parts = normalized.split("/")
        if len(parts) >= 2 and parts[0] == "skills":
            skill_name = parts[1]
            if skill_name:
                updates.setdefault(skill_name, current_time)
    return updates


@lru_cache(maxsize=8)
def _cached_scan(repo_path: str, head: str) -> dict[str, str]:
    del head  # HEAD participates in the cache key and invalidates on every commit.
    return _scan_history(Path(repo_path))


def get_skill_last_updates(
    skill_names: list[str], path: Path | None = None
) -> dict[str, str | None]:
    """返回每个 Skill 目录最近一次 Git commit 的 committer time。"""

    repo = (path or ROOT_DIR).resolve()
    head = _read_head(repo)
    if head is None:
        return {name: None for name in skill_names}

    all_updates = _cached_scan(str(repo), head)
    return {name: all_updates.get(name) for name in skill_names}
