"""Agent 适配器基类"""

from __future__ import annotations

import hashlib
import os
import shutil
from abc import ABC, abstractmethod
from pathlib import Path

from skillmgr.file_rules import (
    collect_preserve_patterns,
    is_ignored_part,
    is_ignored_relpath,
    is_link_or_junction,
    is_preserved_relpath,
    iter_managed_files,
)
from skillmgr.models import Skill


class AgentAdapter(ABC):
    """所有 Agent 适配器必须继承此基类"""

    agent_name: str = ""
    default_skill_path: str = ""
    skill_file_ext: str = ".md"  # 默认 skill 文件扩展名

    # ------------------------------------------------------------------
    # 必须实现
    # ------------------------------------------------------------------

    @abstractmethod
    def transform_content(self, skill: Skill) -> str:
        """将 skill 内容转换为该 Agent 特定的格式。

        大多数 Agent 直接使用 markdown，可直接返回 skill.content。
        """
        ...

    # ------------------------------------------------------------------
    # 可选覆盖
    # ------------------------------------------------------------------

    def skill_filename(self, skill: Skill) -> str:
        """该 Agent 中 skill 文件的文件名（含扩展名）"""
        return f"SKILL{self.skill_file_ext}"

    # ------------------------------------------------------------------
    # 通用实现（一般不需要覆盖）
    # ------------------------------------------------------------------

    def install_skill(self, skill: Skill, target_dir: Path) -> bool:
        """将 skill 安装到目标目录（目录结构：target_dir/skill_name/SKILL.md），返回是否有实际变更"""
        skill_dir = target_dir / skill.meta.name
        skill_dir.mkdir(parents=True, exist_ok=True)

        # 1. 同步附加文件（除 skill.yaml 和 skill.md 之外的所有文件）
        changed = self._sync_extra_files(skill, skill_dir)

        # 2. 写入 SKILL.md
        filepath = skill_dir / self.skill_filename(skill)
        new_content = self.transform_content(skill)

        if filepath.exists():
            # write_text() 按平台换行写出（Windows 为 CRLF），比对也要按文本语义进行：
            # 磁盘字节的 md5 与内存里 LF 内容的 md5 恒不相等，否则每次都被误判为有变更
            old_bytes = filepath.read_bytes()
            old_content = old_bytes.decode("utf-8", errors="replace").replace("\r\n", "\n")
            if old_content == new_content and not changed:
                return False  # 无变更
        else:
            changed = True

        filepath.write_text(new_content, encoding="utf-8")
        return True

    def _sync_extra_files(self, skill: Skill, dest_dir: Path) -> bool:
        """将 skill 源目录中的附加文件同步到目标目录。

        - 排除顶层 skill.yaml 和 skill.md/SKILL.md（大小写不敏感）
        - 跳过 .git / __pycache__ / *.pyc 等噪音文件
        - 保护目标端私有文件（.env*、skill.yaml preserve 列表、skill 内 .gitignore 规则）不被覆盖或误删
        """
        source_dir = skill.source_dir
        if not source_dir:
            return False
        src = Path(source_dir)
        if not src.is_dir():
            return False

        preserve_patterns = collect_preserve_patterns(skill.meta.preserve, src)
        changed = False
        expected_files: set[str] = set()
        expected_dirs: set[str] = set()

        for rel_posix, item in iter_managed_files(
            src,
            preserve_patterns,
            skip_top_meta=True,
            skip_top_main_md=True,
        ):
            expected_files.add(rel_posix)
            rel = Path(rel_posix)
            for parent in rel.parents:
                if parent != Path("."):
                    expected_dirs.add(parent.as_posix())
            target = dest_dir / rel
            if target.exists() or is_link_or_junction(target):
                # 目标是目录符号链接 / Windows Directory Junction（例如运行期创建的挂载联接）：
                # 保留联接本身，避免把 Git 里的 Unix symlink 文本占位文件强行覆盖上去或报 PermissionError
                if is_link_or_junction(target):
                    continue
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    old_hash = hashlib.md5(target.read_bytes()).hexdigest()
                    new_hash = hashlib.md5(item.read_bytes()).hexdigest()
                    if old_hash == new_hash:
                        continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
            changed = True

        # 清理目标目录中源目录已不存在的非受保护文件（os.walk 剪枝，绝不进入 node_modules/.git/__pycache__/.venv 或 Junction/Symlink）
        skill_fn_lower = self.skill_filename(skill).lower()
        protected_dirs: set[str] = set()
        candidate_dirs: list[Path] = []
        dest_str = str(dest_dir)

        for dirpath, dirnames, filenames in os.walk(dest_str):
            rel_dir = os.path.relpath(dirpath, dest_str)
            rel_dir_posix = "" if rel_dir == "." else rel_dir.replace("\\", "/")

            kept_dirs: list[str] = []
            for dname in dirnames:
                d_rel = f"{rel_dir_posix}/{dname}" if rel_dir_posix else dname
                full_d = Path(dirpath) / dname
                if is_ignored_part(dname) or is_preserved_relpath(d_rel, preserve_patterns) or is_link_or_junction(full_d):
                    # 保护该目录/联接及其所有祖先目录，绝不进入也不删除
                    p = Path(d_rel)
                    protected_dirs.add(d_rel)
                    for parent in p.parents:
                        if parent != Path("."):
                            protected_dirs.add(parent.as_posix())
                    continue
                kept_dirs.append(dname)
                candidate_dirs.append(full_d)
            dirnames[:] = kept_dirs

            for fname in filenames:
                rel_posix = f"{rel_dir_posix}/{fname}" if rel_dir_posix else fname
                if not rel_dir_posix and fname.lower() == skill_fn_lower:
                    continue
                full_f = Path(dirpath) / fname
                if is_ignored_part(fname) or is_preserved_relpath(rel_posix, preserve_patterns) or is_link_or_junction(full_f):
                    for parent in Path(rel_posix).parents:
                        if parent != Path("."):
                            protected_dirs.add(parent.as_posix())
                    continue
                if rel_posix not in expected_files:
                    full_f.unlink()
                    changed = True

        # 按深度倒序删除多余且为空的目录
        candidate_dirs.sort(key=lambda p: len(p.relative_to(dest_dir).parts), reverse=True)
        for item in candidate_dirs:
            rel_posix = item.relative_to(dest_dir).as_posix()
            if rel_posix in expected_dirs or rel_posix in protected_dirs:
                continue
            try:
                if not any(item.iterdir()):
                    item.rmdir()
                    changed = True
            except OSError:
                pass

        return changed

    def uninstall_skill(self, skill_name: str, target_dir: Path) -> bool:
        """从目标目录移除 skill"""
        import shutil
        # 目录结构
        skill_dir = target_dir / skill_name
        if skill_dir.is_dir():
            shutil.rmtree(skill_dir)
            return True
        # 扁平结构兼容
        filepath = target_dir / f"{skill_name}{self.skill_file_ext}"
        if filepath.exists():
            filepath.unlink()
            return True
        return False

    def list_installed_skills(self, target_dir: Path) -> list[str]:
        """列出目标目录中已安装的 skill 名称"""
        if not target_dir.exists():
            return []
        skills = []
        for entry in target_dir.iterdir():
            # 目录结构：子目录里有 SKILL.md 或 skill.md
            if entry.is_dir():
                if (entry / "SKILL.md").exists() or (entry / "skill.md").exists():
                    skills.append(entry.name)
            # 扁平结构
            elif entry.is_file() and entry.suffix == self.skill_file_ext:
                skills.append(entry.stem)
        return sorted(skills)

    def is_skill_installed(self, skill_name: str, target_dir: Path) -> bool:
        """检查某个 skill 是否已安装"""
        # 目录结构
        skill_dir = target_dir / skill_name
        if skill_dir.is_dir() and ((skill_dir / "SKILL.md").exists() or (skill_dir / "skill.md").exists()):
            return True
        # 扁平结构
        filepath = target_dir / f"{skill_name}{self.skill_file_ext}"
        return filepath.exists()
