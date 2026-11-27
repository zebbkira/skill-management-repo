"""Web Git 同步记录的模型与本机持久化。"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from skillmgr.config import ROOT_DIR

MAX_HISTORY = 50
HISTORY_FILE = ROOT_DIR / ".skillmgr" / "sync-history.json"
_HISTORY_LOCK = threading.Lock()


class GitCommitDetail(BaseModel):
    """一次同步涉及的 Git commit。"""

    sha: str
    subject: str
    author: str
    committed_at: str


class GitFileChange(BaseModel):
    """一次同步涉及的单个文件变化。"""

    status: Literal["A", "M", "D", "R"]
    path: str
    old_path: str | None = None


class SyncSummary(BaseModel):
    """同步提交和文件变化计数。"""

    commits: int = 0
    files: int = 0
    added: int = 0
    modified: int = 0
    deleted: int = 0
    renamed: int = 0


class SyncErrorDetail(BaseModel):
    """已脱敏的 Git 失败详情。"""

    stage: Literal["inspect", "add", "commit", "pull", "rebase", "push"]
    exit_code: int | None = None
    detail: str


class SyncRecord(BaseModel):
    """一次 Web Pull 或 Push 的完整结果。"""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    operation: Literal["pull", "push"]
    status: Literal["success", "error"]
    stage: Literal["inspect", "add", "commit", "pull", "rebase", "push", "complete"]
    started_at: str
    finished_at: str
    device_id: str = ""
    branch: str
    before_head: str | None = None
    after_head: str | None = None
    message: str
    commits: list[GitCommitDetail] = Field(default_factory=list)
    files: list[GitFileChange] = Field(default_factory=list)
    summary: SyncSummary = Field(default_factory=SyncSummary)
    error: SyncErrorDetail | None = None
    warning: str | None = None


def _read_history(
    path: Path, limit: int
) -> tuple[list[SyncRecord], str | None]:
    if not path.exists():
        return [], None

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
            raise ValueError("根对象必须包含 records 数组")
        records = [SyncRecord.model_validate(item) for item in payload["records"]]
    except (json.JSONDecodeError, ValidationError, TypeError, ValueError) as exc:
        return [], f"同步记录文件已损坏: {exc}"
    except OSError as exc:
        return [], f"同步记录读取失败: {exc}"

    records.sort(key=lambda item: item.finished_at, reverse=True)
    return records[:limit], None


def load_sync_history(
    limit: int = MAX_HISTORY, path: Path | None = None
) -> tuple[list[SyncRecord], str | None]:
    """读取最近的 Web Git 同步记录。"""

    normalized_limit = max(1, min(limit, MAX_HISTORY))
    return _read_history(path or HISTORY_FILE, normalized_limit)


def append_sync_record(record: SyncRecord, path: Path | None = None) -> str | None:
    """原子追加同步记录；失败时返回警告，不抛出到 Git 操作。"""

    target = path or HISTORY_FILE
    temp_path: Path | None = None

    with _HISTORY_LOCK:
        existing, warning = _read_history(target, MAX_HISTORY)
        if warning:
            return warning

        records = [record, *(item for item in existing if item.id != record.id)]
        records.sort(key=lambda item: item.finished_at, reverse=True)
        records = records[:MAX_HISTORY]
        payload = {"records": [item.model_dump() for item in records]}

        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            file_descriptor, temp_name = tempfile.mkstemp(
                dir=target.parent,
                prefix="sync-history-",
                suffix=".tmp",
            )
            temp_path = Path(temp_name)
            with os.fdopen(file_descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, target)
            temp_path = None
            return None
        except OSError as exc:
            return f"记录保存失败: {exc}"
        finally:
            if temp_path is not None and temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass
