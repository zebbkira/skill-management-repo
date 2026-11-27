"""上游更新源（source）检查、裁剪预览 Diff、安全应用与 pin commit 集成单测。"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skillmgr import registry, sync, upstream
from skillmgr.models import Skill, SkillMeta, SkillSource


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {res.stderr}")
    return res.stdout.strip()


class UpstreamEngineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.skills_dir = self.root / "skills"
        self.skills_dir.mkdir()
        self.cache_file = self.root / ".skillmgr" / "upstream-cache.json"

        # 搭建一个本地模拟上游 monorepo Git 仓库（file:// 可直接 ls-remote / clone）
        self.remote_repo = self.root / "remote-monorepo"
        self.remote_repo.mkdir()
        _git(self.remote_repo, "init", "-b", "main")
        _git(self.remote_repo, "config", "user.email", "up@example.com")
        _git(self.remote_repo, "config", "user.name", "Upstream")

        # v1: monorepo/skills/demo + 需要被 exclude 裁剪掉的 README.md 和 demos/
        demo_src = self.remote_repo / "skills" / "demo"
        (demo_src / "scripts").mkdir(parents=True)
        (demo_src / "demos").mkdir(parents=True)
        (demo_src / "SKILL.md").write_text("# Demo v1\n", encoding="utf-8")
        (demo_src / "scripts" / "run.py").write_text("print('v1')\n", encoding="utf-8")
        (demo_src / "README.md").write_text("# Upstream README\n", encoding="utf-8")
        (demo_src / "demos" / "preview.gif").write_bytes(b"GIF89a")
        _git(self.remote_repo, "add", "-A")
        _git(self.remote_repo, "commit", "-m", "release v1")
        self.commit_v1 = _git(self.remote_repo, "rev-parse", "HEAD")

        # 隔离所有模块全局路径
        patchers = [
            patch.object(registry, "SKILLS_DIR", self.skills_dir),
            patch.object(sync, "SKILLS_DIR", self.skills_dir),
            patch.object(upstream, "SKILLS_DIR", self.skills_dir),
            patch.object(upstream, "UPSTREAM_CACHE_FILE", self.cache_file),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

        # 在中心仓库创建已绑定该上游的 skill（v1）和一个手动维护的 skill
        src = SkillSource(
            type="git",
            url=str(self.remote_repo),
            ref="main",
            subdir="skills/demo",
            commit=self.commit_v1,
            exclude=["README*", "demos/"],
        )
        registry.save_skill(
            Skill(
                meta=SkillMeta(name="demo", description="本地自定义描述", category="效率工具", source=src),
                content="# Demo v1\n",
            )
        )
        (self.skills_dir / "demo" / "scripts").mkdir()
        (self.skills_dir / "demo" / "scripts" / "run.py").write_text("print('v1')\n", encoding="utf-8")

        registry.save_skill(
            Skill(meta=SkillMeta(name="local-only", description="手动维护"), content="# Local\n")
        )

    def test_check_up_to_date_and_manual_classification(self):
        report = upstream.check_upstreams()
        self.assertEqual("up_to_date", report["results"]["demo"]["status"])
        self.assertEqual("manual", report["results"]["local-only"]["status"])
        self.assertEqual(1, report["summary"]["up_to_date"])
        self.assertEqual(1, report["summary"]["manual"])

        # 缓存仅保存非 manual 项
        cached = upstream.load_upstream_cache()
        self.assertIn("demo", cached)
        self.assertNotIn("local-only", cached)

    def test_upstream_update_preview_excludes_and_apply_preserves_meta(self):
        # 上游推送 v2 变更（改 SKILL.md、改 scripts/run.py、改 README.md）
        demo_src = self.remote_repo / "skills" / "demo"
        (demo_src / "SKILL.md").write_text("# Demo v2\nNew feature\n", encoding="utf-8")
        (demo_src / "scripts" / "run.py").write_text("print('v2')\n", encoding="utf-8")
        (demo_src / "README.md").write_text("# README v2\n", encoding="utf-8")
        _git(self.remote_repo, "add", "-A")
        _git(self.remote_repo, "commit", "-m", "feat: upgrade demo to v2")
        commit_v2 = _git(self.remote_repo, "rev-parse", "HEAD")

        # 1. check 应检测到 update_available
        report = upstream.check_upstreams(["demo"])
        self.assertEqual("update_available", report["results"]["demo"]["status"])
        self.assertEqual(commit_v2, report["results"]["demo"]["remote_commit"])

        # 2. preview 应返回 diff 且不包含被 exclude 的 README.md / demos/
        prev = upstream.preview_upstream_update("demo")
        self.assertFalse(prev["identical"])
        self.assertEqual(commit_v2, prev["remote_commit"])
        diff_paths = {f["path"] for f in prev["files"]}
        self.assertEqual({"SKILL.md", "scripts/run.py"}, diff_paths)

        # 3. apply 写入中心仓库，剔除 exclude 文件，保留原分类和描述，更新 source.commit
        res = upstream.apply_upstream_update("demo")
        self.assertTrue(res["success"])
        self.assertEqual("# Demo v2\nNew feature\n", (self.skills_dir / "demo" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual("print('v2')\n", (self.skills_dir / "demo" / "scripts" / "run.py").read_text(encoding="utf-8"))
        self.assertFalse((self.skills_dir / "demo" / "README.md").exists())
        self.assertFalse((self.skills_dir / "demo" / "demos").exists())

        meta = registry.load_skill_meta("demo")
        self.assertEqual("效率工具", meta.category)
        self.assertEqual("本地自定义描述", meta.description)
        self.assertEqual(commit_v2, meta.source.commit)

        # 再次检查应为 up_to_date
        self.assertEqual("up_to_date", upstream.load_upstream_cache()["demo"]["status"])

    def test_pin_commit_and_update_source_config(self):
        # 上游 monorepo 的其他无关目录发生提交
        (self.remote_repo / "other.txt").write_text("unrelated\n", encoding="utf-8")
        _git(self.remote_repo, "add", "-A")
        _git(self.remote_repo, "commit", "-m", "chore: unrelated change")
        c2 = _git(self.remote_repo, "rev-parse", "HEAD")

        prev = upstream.preview_upstream_update("demo")
        self.assertTrue(prev["identical"])  # 子目录无差异

        pin_res = upstream.pin_upstream_commit("demo", c2)
        self.assertTrue(pin_res["success"])
        self.assertEqual(c2, registry.load_skill_meta("demo").source.commit)

        # 清除 source 改为本地维护
        clr = upstream.update_skill_source("demo", None)
        self.assertIsNone(clr["source"])
        self.assertIsNone(registry.load_skill_meta("demo").source)
        self.assertNotIn("demo", upstream.load_upstream_cache())


if __name__ == "__main__":
    unittest.main()
