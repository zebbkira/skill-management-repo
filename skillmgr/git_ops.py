"""Git 操作封装"""

from __future__ import annotations

import re
import subprocess
from datetime import datetime
from pathlib import Path

from rich.console import Console

from skillmgr.config import ROOT_DIR
from skillmgr.sync_history import (
    GitCommitDetail,
    GitFileChange,
    SyncErrorDetail,
    SyncRecord,
    SyncSummary,
)

console = Console()


def _run_git(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    """执行 git 命令"""
    cwd = cwd or ROOT_DIR
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return result


def is_git_repo(path: Path | None = None) -> bool:
    """检查当前目录是否是 git 仓库"""
    path = path or ROOT_DIR
    return (path / ".git").is_dir()


def git_init(path: Path | None = None) -> bool:
    """初始化 git 仓库"""
    path = path or ROOT_DIR
    if is_git_repo(path):
        return True
    result = _run_git("init", cwd=path)
    return result.returncode == 0


def git_add_remote(url: str, name: str = "origin", path: Path | None = None) -> bool:
    """添加远程仓库"""
    path = path or ROOT_DIR
    # 先检查是否已存在
    result = _run_git("remote", "get-url", name, cwd=path)
    if result.returncode == 0:
        # 已存在，更新 URL
        result = _run_git("remote", "set-url", name, url, cwd=path)
    else:
        result = _run_git("remote", "add", name, url, cwd=path)
    return result.returncode == 0


def git_pull(branch: str = "main", path: Path | None = None) -> tuple[bool, str]:
    """拉取远程更新"""
    path = path or ROOT_DIR
    result = _run_git("pull", "origin", branch, "--rebase", cwd=path)
    if result.returncode == 0:
        return True, result.stdout.strip()
    return False, result.stderr.strip()


def git_add_all(path: Path | None = None) -> bool:
    """添加所有变更"""
    result = _run_git("add", "-A", cwd=path or ROOT_DIR)
    return result.returncode == 0


def git_commit(message: str, path: Path | None = None) -> tuple[bool, str]:
    """提交变更"""
    result = _run_git("commit", "-m", message, cwd=path or ROOT_DIR)
    if result.returncode == 0:
        return True, result.stdout.strip()
    return False, result.stderr.strip()


def git_push(branch: str = "main", path: Path | None = None) -> tuple[bool, str]:
    """推送到远程"""
    result = _run_git("push", "origin", branch, cwd=path or ROOT_DIR)
    if result.returncode == 0:
        return True, result.stdout.strip()
    return False, result.stderr.strip()


def git_status(path: Path | None = None) -> str:
    """获取 git status 简要信息"""
    result = _run_git("status", "--short", cwd=path or ROOT_DIR)
    return result.stdout.strip()


def has_changes(path: Path | None = None) -> bool:
    """检查是否有未提交的变更"""
    status = git_status(path)
    return len(status) > 0


def _staged_changes(path: Path) -> subprocess.CompletedProcess:
    """检查暂存区：返回码 1 表示有变化，0 表示没有变化。"""

    return _run_git("diff", "--cached", "--quiet", "--exit-code", cwd=path)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def sanitize_git_output(text: str) -> str:
    """清洗 Git 输出中可能出现的凭据。"""

    cleaned = re.sub(
        r"(https?://)[^/@\s]+@",
        r"\1***@",
        text,
        flags=re.IGNORECASE,
    )
    secret_pattern = re.compile(
        r"\b(token|access_token|password|secret)(\s*[:=]\s*)([^\s&]+)",
        flags=re.IGNORECASE,
    )
    return secret_pattern.sub(
        lambda match: f"{match.group(1)}{match.group(2)}***",
        cleaned,
    )


def _command_detail(result: subprocess.CompletedProcess, fallback: str) -> str:
    detail = (result.stderr or "").strip() or (result.stdout or "").strip() or fallback
    return sanitize_git_output(detail)


def _head(path: Path) -> str | None:
    result = _run_git("rev-parse", "HEAD", cwd=path)
    return result.stdout.strip() if result.returncode == 0 else None


def _remote_head(branch: str, path: Path) -> str | None:
    result = _run_git("rev-parse", f"origin/{branch}", cwd=path)
    return result.stdout.strip() if result.returncode == 0 else None


def _collect_commits(revision_range: str, path: Path) -> list[GitCommitDetail]:
    result = _run_git(
        "log",
        "--reverse",
        "--format=%H%x1f%s%x1f%an%x1f%cI",
        revision_range,
        cwd=path,
    )
    if result.returncode != 0:
        return []

    commits: list[GitCommitDetail] = []
    for line in result.stdout.splitlines():
        fields = line.split("\x1f", 3)
        if len(fields) == 4:
            commits.append(
                GitCommitDetail(
                    sha=fields[0],
                    subject=fields[1],
                    author=fields[2],
                    committed_at=fields[3],
                )
            )
    return commits


def _collect_files(old_ref: str, new_ref: str, path: Path) -> list[GitFileChange]:
    result = _run_git("diff", "--name-status", "-M", old_ref, new_ref, cwd=path)
    if result.returncode != 0:
        return []

    files: list[GitFileChange] = []
    for line in result.stdout.splitlines():
        fields = line.split("\t")
        status = fields[0][:1]
        if status == "R" and len(fields) == 3:
            files.append(
                GitFileChange(status="R", old_path=fields[1], path=fields[2])
            )
        elif status in {"A", "M", "D"} and len(fields) == 2:
            files.append(GitFileChange(status=status, path=fields[1]))
    return files


def _summarize(
    commits: list[GitCommitDetail], files: list[GitFileChange]
) -> SyncSummary:
    counts = {
        status: sum(item.status == status for item in files)
        for status in ("A", "M", "D", "R")
    }
    return SyncSummary(
        commits=len(commits),
        files=len(files),
        added=counts["A"],
        modified=counts["M"],
        deleted=counts["D"],
        renamed=counts["R"],
    )


def _error_stage_for_pull(stderr: str) -> str:
    lowered = stderr.lower()
    markers = ("conflict", "could not apply", "rebase in progress")
    return "rebase" if any(marker in lowered for marker in markers) else "pull"


def _failure_record(
    *,
    operation: str,
    stage: str,
    started_at: str,
    branch: str,
    device_id: str,
    before_head: str | None,
    after_head: str | None,
    message: str,
    detail: str,
    exit_code: int | None,
    commits: list[GitCommitDetail] | None = None,
    files: list[GitFileChange] | None = None,
) -> SyncRecord:
    commit_items = commits or []
    file_items = files or []
    return SyncRecord(
        operation=operation,
        status="error",
        stage=stage,
        started_at=started_at,
        finished_at=_now_iso(),
        device_id=device_id,
        branch=branch,
        before_head=before_head,
        after_head=after_head,
        message=message,
        commits=commit_items,
        files=file_items,
        summary=_summarize(commit_items, file_items),
        error=SyncErrorDetail(stage=stage, exit_code=exit_code, detail=detail),
    )


def git_pull_detailed(
    branch: str = "main",
    path: Path | None = None,
    device_id: str = "",
) -> SyncRecord:
    """拉取远端更新并返回提交和文件变化。"""

    repo = path or ROOT_DIR
    started_at = _now_iso()
    before_head = _head(repo)
    if before_head is None:
        detail = "无法读取当前 HEAD"
        return _failure_record(
            operation="pull",
            stage="inspect",
            started_at=started_at,
            branch=branch,
            device_id=device_id,
            before_head=None,
            after_head=None,
            message=f"检查失败: {detail}",
            detail=detail,
            exit_code=None,
        )

    result = _run_git("pull", "origin", branch, "--rebase", cwd=repo)
    if result.returncode != 0:
        detail = _command_detail(result, "git pull 执行失败")
        stage = _error_stage_for_pull(detail)
        return _failure_record(
            operation="pull",
            stage=stage,
            started_at=started_at,
            branch=branch,
            device_id=device_id,
            before_head=before_head,
            after_head=_head(repo),
            message=f"拉取失败: {detail}",
            detail=detail,
            exit_code=result.returncode,
        )

    after_head = _head(repo)
    if after_head is None:
        detail = "Pull 完成后无法读取 HEAD"
        return _failure_record(
            operation="pull",
            stage="inspect",
            started_at=started_at,
            branch=branch,
            device_id=device_id,
            before_head=before_head,
            after_head=None,
            message=f"检查失败: {detail}",
            detail=detail,
            exit_code=None,
        )

    if before_head == after_head:
        commits: list[GitCommitDetail] = []
        files: list[GitFileChange] = []
        message = "已经是最新：0 个提交，0 个文件变化"
    else:
        commits = _collect_commits(f"{before_head}..{after_head}", repo)
        files = _collect_files(before_head, after_head, repo)
        message = f"拉取成功：{len(commits)} 个提交，{len(files)} 个文件变化"

    return SyncRecord(
        operation="pull",
        status="success",
        stage="complete",
        started_at=started_at,
        finished_at=_now_iso(),
        device_id=device_id,
        branch=branch,
        before_head=before_head,
        after_head=after_head,
        message=message,
        commits=commits,
        files=files,
        summary=_summarize(commits, files),
    )


def _outgoing_details(
    branch: str, path: Path
) -> tuple[str | None, str | None, list[GitCommitDetail], list[GitFileChange]]:
    remote_head = _remote_head(branch, path)
    local_head = _head(path)
    if remote_head is None or local_head is None or remote_head == local_head:
        return remote_head, local_head, [], []
    return (
        remote_head,
        local_head,
        _collect_commits(f"{remote_head}..{local_head}", path),
        _collect_files(remote_head, local_head, path),
    )


def commit_and_push_detailed(
    message: str,
    branch: str = "main",
    path: Path | None = None,
    device_id: str = "",
) -> SyncRecord:
    """提交本地变化、变基并推送，同时返回实际上传详情。"""

    repo = path or ROOT_DIR
    started_at = _now_iso()
    before_head = _head(repo)
    if before_head is None:
        detail = "无法读取当前 HEAD"
        return _failure_record(
            operation="push",
            stage="inspect",
            started_at=started_at,
            branch=branch,
            device_id=device_id,
            before_head=None,
            after_head=None,
            message=f"检查失败: {detail}",
            detail=detail,
            exit_code=None,
        )

    status_result = _run_git("status", "--short", cwd=repo)
    if status_result.returncode != 0:
        detail = _command_detail(status_result, "git status 执行失败")
        return _failure_record(
            operation="push",
            stage="inspect",
            started_at=started_at,
            branch=branch,
            device_id=device_id,
            before_head=before_head,
            after_head=_head(repo),
            message=f"检查失败: {detail}",
            detail=detail,
            exit_code=status_result.returncode,
        )

    if status_result.stdout.strip():
        add_result = _run_git("add", "-A", cwd=repo)
        if add_result.returncode != 0:
            detail = _command_detail(add_result, "git add -A 执行失败")
            return _failure_record(
                operation="push",
                stage="add",
                started_at=started_at,
                branch=branch,
                device_id=device_id,
                before_head=before_head,
                after_head=_head(repo),
                message=f"添加失败: {detail}",
                detail=detail,
                exit_code=add_result.returncode,
            )

        staged_result = _staged_changes(repo)
        if staged_result.returncode not in (0, 1):
            detail = _command_detail(staged_result, "无法检查暂存区")
            return _failure_record(
                operation="push",
                stage="inspect",
                started_at=started_at,
                branch=branch,
                device_id=device_id,
                before_head=before_head,
                after_head=_head(repo),
                message=f"检查失败: {detail}",
                detail=detail,
                exit_code=staged_result.returncode,
            )

        if staged_result.returncode == 1:
            commit_result = _run_git("commit", "-m", message, cwd=repo)
            if commit_result.returncode != 0:
                detail = _command_detail(commit_result, "git commit 执行失败")
                return _failure_record(
                    operation="push",
                    stage="commit",
                    started_at=started_at,
                    branch=branch,
                    device_id=device_id,
                    before_head=before_head,
                    after_head=_head(repo),
                    message=f"提交失败: {detail}",
                    detail=detail,
                    exit_code=commit_result.returncode,
                )

    pull_record = git_pull_detailed(branch, repo, device_id)
    if pull_record.status == "error":
        remote_head, local_head, commits, files = _outgoing_details(branch, repo)
        error = pull_record.error
        detail = error.detail if error else pull_record.message
        return _failure_record(
            operation="push",
            stage=pull_record.stage,
            started_at=started_at,
            branch=branch,
            device_id=device_id,
            before_head=before_head,
            after_head=local_head,
            message=pull_record.message,
            detail=detail,
            exit_code=error.exit_code if error else None,
            commits=commits,
            files=files,
        )

    remote_head, local_head, commits, files = _outgoing_details(branch, repo)
    if remote_head is None or local_head is None:
        detail = "无法读取本地或远端分支 HEAD"
        return _failure_record(
            operation="push",
            stage="inspect",
            started_at=started_at,
            branch=branch,
            device_id=device_id,
            before_head=before_head,
            after_head=local_head,
            message=f"检查失败: {detail}",
            detail=detail,
            exit_code=None,
            commits=commits,
            files=files,
        )

    push_result = _run_git("push", "origin", branch, cwd=repo)
    if push_result.returncode != 0:
        detail = _command_detail(push_result, "git push 执行失败")
        return _failure_record(
            operation="push",
            stage="push",
            started_at=started_at,
            branch=branch,
            device_id=device_id,
            before_head=before_head,
            after_head=local_head,
            message=f"推送失败: {detail}",
            detail=detail,
            exit_code=push_result.returncode,
            commits=commits,
            files=files,
        )

    detail_message = (
        f"同步并推送成功：{len(commits)} 个提交，{len(files)} 个文件变化"
        if commits or files
        else "远端已是最新：0 个提交，0 个文件变化"
    )
    return SyncRecord(
        operation="push",
        status="success",
        stage="complete",
        started_at=started_at,
        finished_at=_now_iso(),
        device_id=device_id,
        branch=branch,
        before_head=before_head,
        after_head=local_head,
        message=detail_message,
        commits=commits,
        files=files,
        summary=_summarize(commits, files),
    )


def commit_and_push(message: str, branch: str = "main", path: Path | None = None) -> tuple[bool, str]:
    """提交本地变更、变基到最新远端并推送"""
    path = path or ROOT_DIR
    if has_changes(path):
        if not git_add_all(path):
            return False, "添加失败: git add -A 执行失败"

        staged_result = _staged_changes(path)
        if staged_result.returncode not in (0, 1):
            detail = _command_detail(staged_result, "无法检查暂存区")
            return False, f"检查失败: {detail}"

        if staged_result.returncode == 1:
            ok, msg = git_commit(message, path)
            if not ok:
                return False, f"提交失败: {msg}"

    ok, msg = git_pull(branch, path)
    if not ok:
        return False, f"拉取失败: {msg}"

    ok, msg = git_push(branch, path)
    if not ok:
        return False, f"推送失败: {msg}"

    return True, "同步并推送成功"


def clone_repo(url: str, target: Path) -> tuple[bool, str]:
    """克隆远程仓库到指定目录"""
    result = subprocess.run(
        ["git", "clone", url, str(target)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if result.returncode == 0:
        return True, "克隆成功"
    return False, result.stderr.strip()
