"""文件保护、噪音过滤与指纹计算规则。

统一用于：
- Agent 部署（保护本地 .env / preserve / node_modules / .venv 不被覆盖或误删，跳过 __pycache__ 等噪音）
- Scan / 回写导入（不把私有 .env、node_modules 或缓存文件导回中心仓库）
- 基线指纹计算与 Git 历史 blob hash 比对（os.walk 目录剪枝 + stat 缓存）
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
from pathlib import Path
from typing import Iterable, Iterator

# 永不部署、永不导入、永不纳入指纹、且遍历时直接剪枝不进入的目录名
IGNORED_DIR_NAMES: frozenset[str] = frozenset({
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".venv",
    "venv",
})

# 永不部署、永不导入、永不纳入指纹的文件名 / 模式
IGNORED_FILE_NAMES: frozenset[str] = frozenset({
    ".ds_store",
    "thumbs.db",
    "desktop.ini",
})

# Windows 保留设备名（普通文件 API 读写/unlink 会报 OSError，且不能进入 Git 仓库）
_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})

IGNORED_FILE_SUFFIXES: frozenset[str] = frozenset({
    ".pyc",
    ".pyo",
})

# 允许正常同步的 .env 模板文件名（小写）
ENV_TEMPLATE_NAMES: frozenset[str] = frozenset({
    ".env.example",
    ".env.sample",
    ".env.template",
    ".env.dist",
})

# 中心仓库元数据文件名（小写）
META_FILE_NAME = "skill.yaml"
MAIN_SKILL_MD_LOWER = "skill.md"

# 进程内文件哈希缓存：path_str -> (mtime_ns, size, git_blob_sha1)
_BLOB_HASH_CACHE: dict[str, tuple[int, int, str]] = {}
_BLOB_HASH_CACHE_MAX = 50000


def is_ignored_part(part: str) -> bool:
    """判断路径中的单个目录或文件名是否属于噪音/依赖目录或 Windows 保留设备名。"""
    if part in IGNORED_DIR_NAMES:
        return True
    low = part.lower()
    if low in IGNORED_FILE_NAMES:
        return True
    stem = low.split(".", 1)[0]
    if stem in _WINDOWS_RESERVED_NAMES:
        return True
    for suffix in IGNORED_FILE_SUFFIXES:
        if low.endswith(suffix):
            return True
    return False


def is_ignored_relpath(rel_posix: str) -> bool:
    """判断相对路径（POSIX 格式）是否属于应完全忽略的噪音/依赖文件或目录。"""
    parts = [p for p in rel_posix.split("/") if p]
    return any(is_ignored_part(p) for p in parts)


def is_private_env_name(name: str) -> bool:
    """判断文件名是否为私有 .env 文件（排除 .env.example 等模板）。"""
    low = name.lower()
    if low in ENV_TEMPLATE_NAMES:
        return False
    return low == ".env" or low.startswith(".env.")


def parse_gitignore_patterns(skill_dir: Path | None) -> list[str]:
    """读取 skill 目录内自带 .gitignore 中的简单保护模式（忽略注释与否定规则）。"""
    if skill_dir is None:
        return []
    gi = skill_dir / ".gitignore"
    if not gi.is_file():
        return []
    patterns: list[str] = []
    try:
        for raw in gi.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith("!"):
                continue
            patterns.append(line.rstrip("/"))
    except OSError:
        return []
    return patterns


def collect_preserve_patterns(
    preserve: Iterable[str] | None = None,
    skill_dir: Path | None = None,
) -> tuple[str, ...]:
    """合并 skill.yaml 中的 preserve 列表与 skill 目录内 .gitignore 规则。

    保留前导 `/` 语义：`/shots/` 仅锚定根目录，绝不误匹配深层 `references/shots/`。
    """
    merged: list[str] = []
    seen: set[str] = set()
    for pat in list(preserve or ()) + parse_gitignore_patterns(skill_dir):
        raw = pat.strip().rstrip("/")
        if not raw:
            continue
        anchored = raw.startswith("/")
        body = raw.lstrip("/")
        if not body:
            continue
        cleaned = f"/{body}" if anchored else body
        if cleaned not in seen:
            seen.add(cleaned)
            merged.append(cleaned)
    return tuple(merged)


def _matches_pattern(rel_posix: str, pattern: str) -> bool:
    """用 gitignore 风格 glob 规则匹配相对路径。

    - 前导 `/`（如 `/shots`、`/README*`）：仅从根目录锚定匹配，不匹配深层同名目录/文件
    - 不含 `/`（如 `*.log`、`cache`）：匹配任意层级的 basename 或目录名
    - 含中间 `/`（如 `data/*`、`a/b`）：从根目录按相对路径匹配
    """
    if not pattern:
        return False
    norm_rel = rel_posix.strip("/")
    anchored = pattern.startswith("/")
    norm_pat = pattern.strip("/")
    if not norm_pat:
        return False
    if not anchored and "/" not in norm_pat:
        return any(fnmatch.fnmatch(part, norm_pat) for part in norm_rel.split("/"))
    if fnmatch.fnmatch(norm_rel, norm_pat):
        return True
    if norm_rel.startswith(norm_pat + "/") or fnmatch.fnmatch(norm_rel, norm_pat + "/*"):
        return True
    return False


def is_preserved_relpath(rel_posix: str, preserve_patterns: Iterable[str] = ()) -> bool:
    """判断相对路径是否属于受保护的本地私有文件。

    受保护文件不会从源覆盖到目标、不会在清理时删除、也不会导回仓库或计入指纹差异。
    """
    parts = [p for p in rel_posix.split("/") if p]
    if not parts:
        return False
    if any(is_private_env_name(p) for p in parts):
        return True
    for pat in preserve_patterns:
        if _matches_pattern(rel_posix, pat):
            return True
    return False


def is_top_level_meta_or_main_md(rel_posix: str) -> bool:
    """判断是否为顶层 skill.yaml 或顶层 SKILL.md/skill.md。"""
    if "/" in rel_posix:
        return False
    low = rel_posix.lower()
    return low in (META_FILE_NAME, MAIN_SKILL_MD_LOWER)


def normalize_fingerprint_key(rel_posix: str) -> str:
    """规范化指纹键名：顶层 skill.md/SKILL.md 统一记为 'SKILL.md'。"""
    if "/" not in rel_posix and rel_posix.lower() == MAIN_SKILL_MD_LOWER:
        return "SKILL.md"
    return rel_posix


def is_probably_binary(data: bytes) -> bool:
    """与 Git 一致的启发式判断：前 8000 字节包含 NUL 即视为二进制文件。"""
    return b"\0" in data[:8000]


def git_blob_sha1(data: bytes) -> str:
    """计算与 Git `ls-tree` 一致的 blob SHA-1（文本文件自动将 CRLF 规范化为 LF）。"""
    if not is_probably_binary(data):
        data = data.replace(b"\r\n", b"\n")
    header = f"blob {len(data)}\0".encode("ascii")
    return hashlib.sha1(header + data).hexdigest()


def cached_file_blob_sha1(file_path: Path) -> str:
    """按 (path, mtime_ns, size) 缓存文件 git blob SHA-1，避免重复读盘算哈希。"""
    key = str(file_path)
    try:
        st = os.stat(key)
    except OSError:
        return git_blob_sha1(file_path.read_bytes())

    cached = _BLOB_HASH_CACHE.get(key)
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        return cached[2]

    digest = git_blob_sha1(file_path.read_bytes())
    if len(_BLOB_HASH_CACHE) >= _BLOB_HASH_CACHE_MAX:
        _BLOB_HASH_CACHE.clear()
    _BLOB_HASH_CACHE[key] = (st.st_mtime_ns, st.st_size, digest)
    return digest


def is_link_or_junction(path: Path) -> bool:
    """判断路径是否为符号链接或 Windows Directory Junction。"""
    if path.is_symlink():
        return True
    is_junction = getattr(os.path, "isjunction", None)
    if is_junction is not None:
        try:
            return bool(is_junction(str(path)))
        except OSError:
            return False
    return False


def iter_managed_files(
    root: Path,
    preserve_patterns: Iterable[str] = (),
    *,
    skip_top_meta: bool = True,
    skip_top_main_md: bool = False,
) -> Iterator[tuple[str, Path]]:
    """使用带目录剪枝的 os.walk 遍历受管文件，跳过 node_modules/.git/__pycache__/.venv、符号链接/Windows Junction 及 preserve 目录。"""
    patterns = tuple(preserve_patterns)
    root_str = str(root)
    for dirpath, dirnames, filenames in os.walk(root_str):
        rel_dir = os.path.relpath(dirpath, root_str)
        rel_dir_posix = "" if rel_dir == "." else rel_dir.replace("\\", "/")

        # 原地剪枝：遇到忽略目录、符号链接/Windows Junction 或受保护目录直接跳过，绝不递归进入
        kept_dirs: list[str] = []
        for dname in dirnames:
            if is_ignored_part(dname):
                continue
            d_rel = f"{rel_dir_posix}/{dname}" if rel_dir_posix else dname
            if is_preserved_relpath(d_rel, patterns):
                continue
            if is_link_or_junction(Path(dirpath) / dname):
                continue
            kept_dirs.append(dname)
        dirnames[:] = kept_dirs

        for fname in filenames:
            if is_ignored_part(fname):
                continue
            rel_posix = f"{rel_dir_posix}/{fname}" if rel_dir_posix else fname
            if not rel_dir_posix:
                low = fname.lower()
                if skip_top_meta and low == META_FILE_NAME:
                    continue
                if skip_top_main_md and low == MAIN_SKILL_MD_LOWER:
                    continue
            if is_preserved_relpath(rel_posix, patterns):
                continue
            fpath = Path(dirpath) / fname
            if is_link_or_junction(fpath):
                continue
            yield rel_posix, fpath


def compute_dir_fingerprint(
    path: Path,
    preserve_patterns: Iterable[str] = (),
) -> dict[str, str]:
    """计算 skill 目录（或扁平 .md 文件）的受管文件指纹映射 {rel_posix: git_blob_sha1}。

    使用 os.walk 目录剪枝 + stat 缓存，跳过 node_modules/.git/__pycache__/.venv 等目录。
    """
    if path.is_file():
        return {"SKILL.md": cached_file_blob_sha1(path)}
    if not path.is_dir():
        return {}

    fp: dict[str, str] = {}
    for rel_posix, file_path in iter_managed_files(path, preserve_patterns, skip_top_meta=True):
        key = normalize_fingerprint_key(rel_posix)
        fp[key] = cached_file_blob_sha1(file_path)
    return fp
