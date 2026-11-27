"""Agent 适配器基类 install_skill 的变更判定单测"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from skillmgr.adapters.base import AgentAdapter
from skillmgr.models import Skill, SkillMeta

CONTENT = "# demo\n\n第一行\n第二行\n"


class PlainAdapter(AgentAdapter):
    """直接返回原文的最小适配器"""

    def transform_content(self, skill: Skill) -> str:
        return skill.content


class InstallSkillChangeDetectionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.source = root / "repo" / "demo"
        self.source.mkdir(parents=True)
        self.target = root / "agent" / "skills"
        self.adapter = PlainAdapter()

    def install(self, content: str = CONTENT) -> bool:
        skill = Skill(meta=SkillMeta(name="demo"), content=content, source_dir=str(self.source))
        return self.adapter.install_skill(skill, self.target)

    @property
    def skill_file(self) -> Path:
        return self.target / "demo" / "SKILL.md"

    def test_first_install_writes_and_reports_change(self):
        self.assertTrue(self.install())
        self.assertEqual(CONTENT, self.skill_file.read_text(encoding="utf-8"))

    def test_reinstall_reports_no_change(self):
        self.install()

        self.assertFalse(self.install())

    def test_crlf_copy_is_recognized_as_current(self):
        # Windows 上 write_text() 写出的是 CRLF，重复部署时磁盘字节与内存里的 LF 内容不同
        self.skill_file.parent.mkdir(parents=True)
        self.skill_file.write_bytes(CONTENT.replace("\n", "\r\n").encode("utf-8"))
        before = self.skill_file.read_bytes()

        self.assertFalse(self.install())
        self.assertEqual(before, self.skill_file.read_bytes())

    def test_content_change_is_detected(self):
        self.install()

        self.assertTrue(self.install(CONTENT + "第三行\n"))
        self.assertEqual(CONTENT + "第三行\n", self.skill_file.read_text(encoding="utf-8"))

    def test_extra_files_add_modify_remove(self):
        extra = self.source / "references" / "notes.md"
        extra.parent.mkdir()
        extra.write_text("v1\n", encoding="utf-8")
        deployed = self.target / "demo" / "references" / "notes.md"

        self.assertTrue(self.install())  # 新增附加文件
        self.assertFalse(self.install())

        extra.write_text("v2\n", encoding="utf-8")
        self.assertTrue(self.install())  # 附加文件内容变化
        self.assertEqual("v2\n", deployed.read_text(encoding="utf-8"))

        extra.unlink()
        extra.parent.rmdir()
        self.assertTrue(self.install())  # 仓库已删除 → agent 副本同步清理
        self.assertFalse(deployed.parent.exists())

    def test_non_utf8_target_is_overwritten(self):
        self.skill_file.parent.mkdir(parents=True)
        self.skill_file.write_bytes("# 示例\n".encode("gbk"))

        self.assertTrue(self.install())
        self.assertEqual(CONTENT, self.skill_file.read_text(encoding="utf-8"))

    def test_preserves_local_env_and_skips_noise_files(self):
        # 源目录有 .env、.env.example、__pycache__/*.pyc、子目录里的 skill.md
        (self.source / ".env").write_text("SOURCE_SECRET=do-not-copy\n", encoding="utf-8")
        (self.source / ".env.example").write_text("API_KEY=your-key\n", encoding="utf-8")
        pycache = self.source / "scripts" / "__pycache__"
        pycache.mkdir(parents=True)
        (pycache / "tool.cpython-312.pyc").write_bytes(b"\x00\x01\x02")
        (self.source / "references").mkdir()
        (self.source / "references" / "skill.md").write_text("nested ref\n", encoding="utf-8")

        # 目标端提前存在用户私有 .env、.env.local 和本地安装的 node_modules
        dest = self.target / "demo"
        dest.mkdir(parents=True)
        (dest / ".env").write_text("USER_KEY=keep-me\n", encoding="utf-8")
        (dest / ".env.local").write_text("LOCAL=1\n", encoding="utf-8")
        nm = dest / "workbench" / "node_modules" / "pkg"
        nm.mkdir(parents=True)
        (nm / "index.js").write_text("module.exports = 1;\n", encoding="utf-8")

        self.assertTrue(self.install())

        # 目标端私有 .env 和本地 node_modules 完好无损，未被源覆盖也未被清理删除
        self.assertEqual("USER_KEY=keep-me\n", (dest / ".env").read_text(encoding="utf-8"))
        self.assertEqual("LOCAL=1\n", (dest / ".env.local").read_text(encoding="utf-8"))
        self.assertEqual("module.exports = 1;\n", (nm / "index.js").read_text(encoding="utf-8"))
        # .env.example 正常部署
        self.assertTrue((dest / ".env.example").exists())
        # __pycache__ / .pyc 未被部署
        self.assertFalse((dest / "scripts" / "__pycache__").exists())
        # 子目录中的 references/skill.md 未被误排除
        self.assertEqual("nested ref\n", (dest / "references" / "skill.md").read_text(encoding="utf-8"))

        # 再次部署应判定为无变更
        self.assertFalse(self.install())

    def test_preserve_rules_from_meta_and_gitignore(self):
        (self.source / ".gitignore").write_text("runtime.log\ncache/\n", encoding="utf-8")
        dest = self.target / "demo"
        (dest / "data").mkdir(parents=True)
        (dest / "config.json").write_text('{"token":"secret"}', encoding="utf-8")
        (dest / "data" / "state.db").write_bytes(b"\x00db")
        (dest / "runtime.log").write_text("log line\n", encoding="utf-8")
        (dest / "cache").mkdir()
        (dest / "cache" / "tmp.txt").write_text("cached\n", encoding="utf-8")
        (dest / "obsolete.txt").write_text("remove me\n", encoding="utf-8")

        skill = Skill(
            meta=SkillMeta(name="demo", preserve=["config.json", "data/*"]),
            content=CONTENT,
            source_dir=str(self.source),
        )
        self.assertTrue(self.adapter.install_skill(skill, self.target))

        self.assertEqual('{"token":"secret"}', (dest / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(b"\x00db", (dest / "data" / "state.db").read_bytes())
        self.assertTrue((dest / "runtime.log").exists())
        self.assertTrue((dest / "cache" / "tmp.txt").exists())
        # 未受保护的多余文件仍被清理
        self.assertFalse((dest / "obsolete.txt").exists())

    def test_windows_reserved_names_are_ignored(self):
        from skillmgr.file_rules import is_ignored_part, is_ignored_relpath
        for name in ("nul", "NUL", "nul.txt", "con", "aux", "com1", "lpt9"):
            self.assertTrue(is_ignored_part(name), name)
            self.assertTrue(is_ignored_relpath(f"sub/{name}"), name)
        self.assertFalse(is_ignored_part("nullable.py"))
        self.assertFalse(is_ignored_part("config.json"))

    def test_anchored_gitignore_pattern_only_matches_root(self):
        from skillmgr.file_rules import collect_preserve_patterns, is_preserved_relpath

        (self.source / ".gitignore").write_text("/shots/\n/README.md\ncache/\n", encoding="utf-8")
        patterns = collect_preserve_patterns([], self.source)

        # 前导 / 只匹配根目录，绝不误伤深层同名目录/文件
        self.assertTrue(is_preserved_relpath("shots/foo.md", patterns))
        self.assertFalse(is_preserved_relpath("references/shots/camera/a.md", patterns))
        self.assertTrue(is_preserved_relpath("README.md", patterns))
        self.assertFalse(is_preserved_relpath("demos/README.md", patterns))
        # 不带前导 / 的仍匹配任意层级
        self.assertTrue(is_preserved_relpath("sub/cache/x.tmp", patterns))


if __name__ == "__main__":
    import unittest

    unittest.main()
