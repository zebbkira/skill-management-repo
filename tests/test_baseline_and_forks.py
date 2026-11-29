"""基线认领、细粒度同步状态、安全一键更新、scan 改造与设备副本清理的集成单测。"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skillmgr import deploy_state, forks, registry, sync
from skillmgr.deploy_state import (
    _cached_skill_history_fingerprints,
    evaluate_skill_status,
    load_agent_state,
)
from skillmgr.models import AgentConfig, AppConfig, DeviceConfig, DeviceReport, SkillMeta


def _git(repo: Path, *args: str) -> None:
    res = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {res.stderr}")


class BaselineScanAndForksTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.skills_dir = self.root / "skills"
        self.skills_dir.mkdir()
        self.registry_dir = self.root / "registry" / "devices"
        self.registry_dir.mkdir(parents=True)
        self.state_dir = self.root / ".skillmgr" / "deploy-state"
        self.agent_a_dir = self.root / "agents" / "claude"
        self.agent_b_dir = self.root / "agents" / "codex"
        self.agent_a_dir.mkdir(parents=True)
        self.agent_b_dir.mkdir(parents=True)

        # 初始化独立临时 git 仓库，用于测试历史基线认领
        _git(self.root, "init")
        _git(self.root, "config", "user.email", "test@example.com")
        _git(self.root, "config", "user.name", "Tester")

        self.config = AppConfig(
            device=DeviceConfig(id="home-desktop", name="主力机", type="terminal"),
            agents={
                "claude": AgentConfig(enabled=True, skill_path=str(self.agent_a_dir)),
                "codex": AgentConfig(enabled=True, skill_path=str(self.agent_b_dir)),
            },
        )

        # 隔离所有模块里的全局路径常量，绝不触碰真实仓库
        patchers = [
            patch.object(registry, "SKILLS_DIR", self.skills_dir),
            patch.object(sync, "SKILLS_DIR", self.skills_dir),
            patch.object(sync, "REGISTRY_DIR", self.registry_dir),
            patch.object(forks, "SKILLS_DIR", self.skills_dir),
            patch.object(deploy_state, "DEPLOY_STATE_DIR", self.state_dir),
            patch.object(deploy_state, "ROOT_DIR", self.root),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        _cached_skill_history_fingerprints.cache_clear()

    def _create_repo_skill(
        self,
        name: str,
        md_content: str,
        extra_files: dict[str, str] | None = None,
        *,
        md_filename: str = "SKILL.md",
        category: str = "效率工具",
        preserve: list[str] | None = None,
    ) -> Path:
        d = self.skills_dir / name
        d.mkdir(parents=True, exist_ok=True)
        (d / md_filename).write_text(md_content, encoding="utf-8")
        meta = SkillMeta(
            name=name,
            description=f"desc for {name}",
            category=category,
            preserve=preserve or [],
        )
        registry.save_skill(registry.Skill(meta=meta, content=md_content, source_dir=str(d)))
        for rel, body in (extra_files or {}).items():
            p = d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
        return d

    def _commit_all(self, msg: str) -> str:
        _git(self.root, "add", "-A")
        _git(self.root, "commit", "-m", msg)
        _cached_skill_history_fingerprints.cache_clear()
        return deploy_state.get_repo_head(self.root) or ""

    # ------------------------------------------------------------------
    # 1. 跨平台 SKILL.md 大小写加载与保存
    # ------------------------------------------------------------------
    def test_load_and_save_preserves_uppercase_skill_md(self):
        d = self._create_repo_skill("upper-demo", "# Upper V1\n", md_filename="SKILL.md")
        loaded = registry.load_skill("upper-demo")
        self.assertIsNotNone(loaded)
        self.assertEqual("# Upper V1\n", loaded.content)

        registry.update_skill("upper-demo", content="# Upper V2\n")
        self.assertEqual("# Upper V2\n", (d / "SKILL.md").read_text(encoding="utf-8"))

    # ------------------------------------------------------------------
    # 2. 历史遗留自动基线认领（①当前一致 / ②历史版本 / ③无法匹配）
    # ------------------------------------------------------------------
    def test_auto_adopt_current_history_and_unadopted(self):
        # 提交 v1
        self._create_repo_skill("alpha", "# Alpha v1\n", {"scripts/run.py": "print(1)\n"})
        self._create_repo_skill("beta", "# Beta v1\n")
        self._create_repo_skill("gamma", "# Gamma v1\n")
        c1 = self._commit_all("v1")

        # 提交 v2：升级 beta 到 v2
        (self.skills_dir / "beta" / "SKILL.md").write_text("# Beta v2\n", encoding="utf-8")
        self._commit_all("v2")

        # 模拟 Agent 目录下已有旧安装（没有任何基线文件）
        # alpha = 当前一致 (①)
        (self.agent_a_dir / "alpha" / "scripts").mkdir(parents=True)
        (self.agent_a_dir / "alpha" / "SKILL.md").write_text("# Alpha v1\n", encoding="utf-8")
        (self.agent_a_dir / "alpha" / "scripts" / "run.py").write_text("print(1)\n", encoding="utf-8")
        # 附加一个本地 .env 不应影响认领
        (self.agent_a_dir / "alpha" / ".env").write_text("SECRET=123\n", encoding="utf-8")

        # beta = 历史 v1 版本 (②)
        (self.agent_a_dir / "beta").mkdir(parents=True)
        (self.agent_a_dir / "beta" / "SKILL.md").write_text("# Beta v1\n", encoding="utf-8")

        # gamma = 本地自定义魔改，历史中不存在 (③)
        (self.agent_a_dir / "gamma").mkdir(parents=True)
        (self.agent_a_dir / "gamma" / "SKILL.md").write_text("# Gamma custom\n", encoding="utf-8")

        statuses, _ = sync.get_sync_status(self.config)
        st_map = {(s.skill_name, s.agent_name): s for s in statuses}

        self.assertEqual("installed", st_map[("alpha", "claude")].status)
        self.assertEqual("auto_current", st_map[("alpha", "claude")].adopted_from)

        self.assertEqual("outdated", st_map[("beta", "claude")].status)
        self.assertEqual("auto_history", st_map[("beta", "claude")].adopted_from)
        self.assertEqual(c1, st_map[("beta", "claude")].baseline_commit)

        self.assertEqual("unadopted", st_map[("gamma", "claude")].status)
        self.assertIsNone(st_map[("gamma", "claude")].adopted_from)

        # 验证基线持久化：alpha & beta 已写入，gamma 未写入
        saved = load_agent_state("claude", self.state_dir)
        self.assertIn("alpha", saved.skills)
        self.assertIn("beta", saved.skills)
        self.assertNotIn("gamma", saved.skills)

    # ------------------------------------------------------------------
    # 3. 安全「一键更新」：只更 outdated，跳过 modified / conflict / unadopted / ignored
    # ------------------------------------------------------------------
    def test_selected_safe_update_rechecks_stale_dashboard_targets(self):
        for name in ("selected", "unselected"):
            self._create_repo_skill(name, f"# {name} v1\n")
        self._commit_all("baseline")
        for agent in ("claude", "codex"):
            for name in ("selected", "unselected"):
                sync.deploy_skill_to_agent(name, agent, self.config)
        for name in ("selected", "unselected"):
            (self.skills_dir / name / "SKILL.md").write_text(f"# {name} v2\n", encoding="utf-8")

        statuses, _ = sync.get_sync_status(self.config)
        self.assertTrue(all(item.status == "outdated" for item in statuses))
        edited = self.agent_b_dir / "selected" / "SKILL.md"
        edited.write_text("# keep local edit\n", encoding="utf-8")
        deleted = self.agent_b_dir / "unselected" / "SKILL.md"
        deleted.unlink()

        results_a = sync.update_agent_skills("claude", ["selected"], self.config, outdated_only=True)
        results_b = sync.update_agent_skills("codex", ["selected", "unselected"], self.config, outdated_only=True)
        self.assertEqual([("selected", True)], [(name, changed) for name, changed, _ in results_a])
        self.assertEqual(
            [("selected", False), ("unselected", False)], [(name, changed) for name, changed, _ in results_b]
        )
        self.assertEqual("# selected v2\n", (self.agent_a_dir / "selected" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual("# unselected v1\n", (self.agent_a_dir / "unselected" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual("# keep local edit\n", edited.read_text(encoding="utf-8"))
        self.assertFalse(deleted.exists())

    def test_safe_agent_update_protects_local_changes(self):
        for name in ("s-outdated", "s-modified", "s-conflict", "s-unadopted", "s-ignored"):
            self._create_repo_skill(name, f"# {name} v1\n")
        self._commit_all("init")

        # 正常部署前 4 个建立基线（s-unadopted 手动放不同内容不建基线）
        for name in ("s-outdated", "s-modified", "s-conflict", "s-ignored"):
            sync.deploy_skill_to_agent(name, "claude", self.config)

        # 造 5 种场景
        # 1) s-outdated: 仅仓库升级
        (self.skills_dir / "s-outdated" / "SKILL.md").write_text("# s-outdated v2\n", encoding="utf-8")
        # 2) s-modified: 仅本地修改
        (self.agent_a_dir / "s-modified" / "SKILL.md").write_text("# s-modified local edit\n", encoding="utf-8")
        # 3) s-conflict: 双端都改
        (self.skills_dir / "s-conflict" / "SKILL.md").write_text("# s-conflict repo v2\n", encoding="utf-8")
        (self.agent_a_dir / "s-conflict" / "SKILL.md").write_text("# s-conflict local edit\n", encoding="utf-8")
        # 4) s-unadopted: 无基线且内容不匹配
        (self.agent_a_dir / "s-unadopted").mkdir(parents=True)
        (self.agent_a_dir / "s-unadopted" / "SKILL.md").write_text("# s-unadopted custom\n", encoding="utf-8")
        # 5) s-ignored: 标记暂不管理，且仓库升级
        sync.resolve_agent_skill("s-ignored", "claude", "ignore", self.config)
        (self.skills_dir / "s-ignored" / "SKILL.md").write_text("# s-ignored v2\n", encoding="utf-8")
        self._commit_all("repo updates")

        # 执行安全一键更新
        results = dict((n, (c, m)) for n, c, m in sync.update_agent_skills("claude", None, self.config))

        # 只有 s-outdated 被实际更新
        self.assertTrue(results["s-outdated"][0])
        self.assertEqual("# s-outdated v2\n", (self.agent_a_dir / "s-outdated" / "SKILL.md").read_text(encoding="utf-8"))

        # 其余 4 个全部安全跳过，本地内容毫发无损
        for protected in ("s-modified", "s-conflict", "s-unadopted", "s-ignored"):
            self.assertFalse(results[protected][0], f"{protected} should not be overwritten")
        self.assertEqual("# s-modified local edit\n", (self.agent_a_dir / "s-modified" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual("# s-conflict local edit\n", (self.agent_a_dir / "s-conflict" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual("# s-unadopted custom\n", (self.agent_a_dir / "s-unadopted" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual("# s-ignored v1\n", (self.agent_a_dir / "s-ignored" / "SKILL.md").read_text(encoding="utf-8"))

    # ------------------------------------------------------------------
    # 4. Diff & 三种解决策略（use_repo / use_local / ignore / unignore）
    # ------------------------------------------------------------------
    def test_diff_and_resolve_actions(self):
        self._create_repo_skill("shared", "# Repo v1\n", {"scripts/a.py": "x = 1\n"}, category="编程开发")
        self._commit_all("shared v1")

        # 两个 Agent 上各自有不同改法（模拟 skill-creator 场景）
        (self.agent_a_dir / "shared" / "scripts").mkdir(parents=True)
        (self.agent_a_dir / "shared" / "SKILL.md").write_text("# Claude Better\n", encoding="utf-8")
        (self.agent_a_dir / "shared" / "scripts" / "a.py").write_text("x = 2\n", encoding="utf-8")
        (self.agent_a_dir / "shared" / ".env").write_text("API=secret\n", encoding="utf-8")

        (self.agent_b_dir / "shared").mkdir(parents=True)
        (self.agent_b_dir / "shared" / "SKILL.md").write_text("# Codex Different\n", encoding="utf-8")

        diff = sync.diff_agent_skill("shared", "claude", self.config)
        self.assertEqual("unadopted", diff["status"])
        self.assertEqual(2, diff["summary"]["modified"])
        # .env 不应出现在 diff 中
        self.assertNotIn(".env", [f["path"] for f in diff["files"]])

        # 对 claude 选择『以本地为准』→ 回写仓库，保留 skill.yaml 分类，不导入 .env，不生成副本
        res = sync.resolve_agent_skill("shared", "claude", "use_local", self.config)
        self.assertTrue(res["success"])
        self.assertEqual("# Claude Better\n", (self.skills_dir / "shared" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual("x = 2\n", (self.skills_dir / "shared" / "scripts" / "a.py").read_text(encoding="utf-8"))
        self.assertFalse((self.skills_dir / "shared" / ".env").exists())
        self.assertEqual("编程开发", registry.load_skill_meta("shared").category)
        self.assertFalse((self.skills_dir / "shared-home-desktop").exists())

        # 对 codex 选择『以仓库为准』→ 同步成 claude 回写后的版本
        res_b = sync.resolve_agent_skill("shared", "codex", "use_repo", self.config)
        self.assertTrue(res_b["success"])
        self.assertEqual("# Claude Better\n", (self.agent_b_dir / "shared" / "SKILL.md").read_text(encoding="utf-8"))

        # ignore & unignore
        sync.resolve_agent_skill("shared", "codex", "ignore", self.config)
        statuses, _ = sync.get_sync_status(self.config)
        st = next(s for s in statuses if s.skill_name == "shared" and s.agent_name == "codex")
        self.assertEqual("ignored", st.status)
        res_un = sync.resolve_agent_skill("shared", "codex", "unignore", self.config)
        self.assertEqual("installed", res_un["status"])

    # ------------------------------------------------------------------
    # 5. scan_and_import 改造：过滤私有文件、自动回写单边修改、冲突返回 needs_review 不再无脑 fork
    # ------------------------------------------------------------------
    def test_scan_filters_private_updates_clean_modified_and_flags_review(self):
        # 5.1 新 skill 带 .env 与 __pycache__
        new_dir = self.agent_a_dir / "fresh-skill"
        (new_dir / "__pycache__").mkdir(parents=True)
        (new_dir / "SKILL.md").write_text("# Fresh\n", encoding="utf-8")
        (new_dir / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
        (new_dir / "__pycache__" / "a.pyc").write_bytes(b"\x00")

        # 5.2 已纳管 skill 的单边修改（只改附加脚本，不改 SKILL.md！）
        self._create_repo_skill("clean-mod", "# Clean\n", {"scripts/work.py": "v=1\n"}, category="数据")
        # 5.3 未认领/多 Agent 不同改法 → 应返回 needs_review，不自动生成 -home-desktop 副本
        self._create_repo_skill("diverged", "# Base\n")
        self._commit_all("seed")

        sync.deploy_skill_to_agent("clean-mod", "claude", self.config)
        (self.agent_a_dir / "clean-mod" / "scripts" / "work.py").write_text("v=2\n", encoding="utf-8")

        (self.agent_a_dir / "diverged").mkdir(parents=True)
        (self.agent_a_dir / "diverged" / "SKILL.md").write_text("# Variant A\n", encoding="utf-8")
        (self.agent_b_dir / "diverged").mkdir(parents=True)
        (self.agent_b_dir / "diverged" / "SKILL.md").write_text("# Variant B\n", encoding="utf-8")

        results = {r["name"]: r for r in registry.scan_and_import(self.config)}

        # fresh-skill 新增，但 .env 与 __pycache__ 未导进仓库
        self.assertEqual("added", results["fresh-skill"]["action"])
        self.assertFalse((self.skills_dir / "fresh-skill" / ".env").exists())
        self.assertFalse((self.skills_dir / "fresh-skill" / "__pycache__").exists())

        # clean-mod 单边改 scripts 被识别并直接回写仓库，保留分类
        self.assertEqual("updated", results["clean-mod"]["action"])
        self.assertEqual("v=2\n", (self.skills_dir / "clean-mod" / "scripts" / "work.py").read_text(encoding="utf-8"))
        self.assertEqual("数据", registry.load_skill_meta("clean-mod").category)

        # diverged 标记 needs_review，不产生 -home-desktop 副本
        self.assertEqual("needs_review", results["diverged"]["action"])
        self.assertFalse((self.skills_dir / "diverged-home-desktop").exists())

    # ------------------------------------------------------------------
    # 6. 设备副本检测、Diff、采纳与丢弃
    # ------------------------------------------------------------------
    def test_forks_list_diff_adopt_and_discard(self):
        # 注册两台设备报告
        sync.save_device_report(DeviceReport(device_id="home-desktop"))
        sync.save_device_report(DeviceReport(device_id="office-laptop"))

        self._create_repo_skill("doc-tool", "# Main v1\n", category="文档")
        self._create_repo_skill("doc-tool-home-desktop", "# Main v1\n", category="")
        self._create_repo_skill("doc-tool-office-laptop", "# Office Enhanced v2\n", category="")

        fork_list = forks.list_skill_forks(self.config)
        by_name = {f["fork_name"]: f for f in fork_list}
        self.assertEqual({"doc-tool-home-desktop", "doc-tool-office-laptop"}, set(by_name.keys()))
        self.assertTrue(by_name["doc-tool-home-desktop"]["identical_to_base"])
        self.assertFalse(by_name["doc-tool-office-laptop"]["identical_to_base"])

        # 查看差异
        diff = forks.diff_skill_fork("doc-tool-office-laptop", self.config)
        self.assertFalse(diff["identical"])
        self.assertEqual(1, diff["summary"]["modified"])

        # 丢弃与主版本一致的副本
        res_dis = forks.resolve_skill_fork("doc-tool-home-desktop", "discard", self.config)
        self.assertTrue(res_dis["success"])
        self.assertFalse((self.skills_dir / "doc-tool-home-desktop").exists())
        self.assertEqual("# Main v1\n", (self.skills_dir / "doc-tool" / "SKILL.md").read_text(encoding="utf-8"))

        # 采纳 office-laptop 副本覆盖主版本并删除副本，主版本分类保留
        res_ad = forks.resolve_skill_fork("doc-tool-office-laptop", "adopt", self.config)
        self.assertTrue(res_ad["success"])
        self.assertFalse((self.skills_dir / "doc-tool-office-laptop").exists())
        self.assertEqual("# Office Enhanced v2\n", (self.skills_dir / "doc-tool" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual("文档", registry.load_skill_meta("doc-tool").category)

    # ------------------------------------------------------------------
    # 7. Scan 两步审核：只读预览、按 Agent+skill 忽略、选择性导入
    # ------------------------------------------------------------------
    def test_scan_preview_per_agent_ignore_and_selective_apply(self):
        # 两个 Agent 上都有 builtin-a（且内容不同），仅 claude 有 extra-b
        (self.agent_a_dir / "builtin-a").mkdir(parents=True)
        (self.agent_a_dir / "builtin-a" / "SKILL.md").write_text("# Builtin Claude\n", encoding="utf-8")
        (self.agent_b_dir / "builtin-a").mkdir(parents=True)
        (self.agent_b_dir / "builtin-a" / "SKILL.md").write_text("# Builtin Codex\n", encoding="utf-8")

        (self.agent_a_dir / "extra-b").mkdir(parents=True)
        (self.agent_a_dir / "extra-b" / "SKILL.md").write_text("# Extra B\n", encoding="utf-8")
        (self.agent_a_dir / "extra-b" / ".env").write_text("SECRET=1\n", encoding="utf-8")

        # 已入库 skill 在 claude 有单边修改
        self._create_repo_skill("mod-me", "# V1\n", category="效率")
        self._commit_all("seed mod-me")
        sync.deploy_skill_to_agent("mod-me", "claude", self.config)
        (self.agent_a_dir / "mod-me" / "SKILL.md").write_text("# V2 from claude\n", encoding="utf-8")

        # 1) 只读预览不写仓库
        prev = registry.preview_scan(self.config)
        self.assertFalse((self.skills_dir / "builtin-a").exists())
        self.assertFalse((self.skills_dir / "extra-b").exists())
        self.assertEqual("# V1\n", (self.skills_dir / "mod-me" / "SKILL.md").read_text(encoding="utf-8"))

        add_map = {item["name"]: item for item in prev["to_add"]}
        self.assertIn("builtin-a", add_map)
        self.assertTrue(add_map["builtin-a"]["divergent_agents"])
        self.assertEqual(["claude", "codex"], [a["agent"] for a in add_map["builtin-a"]["agents"]])
        self.assertEqual(1, len(prev["to_update"]))
        self.assertEqual("mod-me", prev["to_update"][0]["name"])

        # 2) 仅忽略 claude/builtin-a → codex/builtin-a 仍在待审核列表中
        deploy_state.set_scan_ignored("claude", "builtin-a", ignored=True, state_dir=self.state_dir)
        prev2 = registry.preview_scan(self.config)
        add_map2 = {item["name"]: item for item in prev2["to_add"]}
        self.assertEqual(["codex"], [a["agent"] for a in add_map2["builtin-a"]["agents"]])
        self.assertEqual(
            [("claude", "builtin-a")],
            [(ig["agent"], ig["skill_name"]) for ig in prev2["ignored_entries"]],
        )

        # 3) 内容预览过滤 .env
        insp = registry.preview_agent_skill_content("extra-b", "claude", self.config)
        self.assertIn("# Extra B", insp["content"])
        self.assertNotIn(".env", insp["files"])

        # 4) 仅勾选 extra-b 新增 与 mod-me 回写，builtin-a 不勾选
        applied = registry.apply_scan_selection(
            [
                {"name": "extra-b", "action": "add", "source_agent": "claude"},
                {"name": "mod-me", "action": "update", "source_agent": "claude"},
            ],
            self.config,
        )
        self.assertEqual(2, len(applied))
        self.assertTrue((self.skills_dir / "extra-b" / "SKILL.md").exists())
        self.assertFalse((self.skills_dir / "extra-b" / ".env").exists())
        self.assertFalse((self.skills_dir / "builtin-a").exists())  # 未勾选的绝不导入
        self.assertEqual("# V2 from claude\n", (self.skills_dir / "mod-me" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual("效率", registry.load_skill_meta("mod-me").category)

    def test_delete_repo_skills_with_and_without_agent_uninstall(self):
        # 创建两个仓库 skill 并部署到 claude
        self._create_repo_skill("keep-local", "# Keep Local\n")
        self._create_repo_skill("wipe-both", "# Wipe Both\n")
        sync.deploy_skill_to_agent("keep-local", "claude", self.config)
        sync.deploy_skill_to_agent("wipe-both", "claude", self.config)

        self.assertTrue((self.agent_a_dir / "keep-local").exists())
        self.assertTrue((self.agent_a_dir / "wipe-both").exists())

        # 1) 仅删除中心仓库，保留本地 Agent 副本，但清理基线
        res1 = sync.delete_repo_skills(["keep-local", "missing-one"], uninstall_from_agents=False, config=self.config)
        self.assertTrue(res1["success"])
        self.assertEqual(["keep-local"], res1["deleted"])
        self.assertEqual(["missing-one"], res1["not_found"])
        self.assertFalse((self.skills_dir / "keep-local").exists())
        self.assertTrue((self.agent_a_dir / "keep-local").exists())
        self.assertNotIn("keep-local", deploy_state.load_agent_state("claude", self.state_dir).skills)

        # 2) 删除中心仓库并同时卸载本机 Agent 副本
        res2 = sync.delete_repo_skills(["wipe-both"], uninstall_from_agents=True, config=self.config)
        self.assertTrue(res2["success"])
        self.assertEqual(["wipe-both"], res2["deleted"])
        self.assertFalse((self.skills_dir / "wipe-both").exists())
        self.assertFalse((self.agent_a_dir / "wipe-both").exists())
        self.assertEqual(1, len(res2["uninstalled"]))
        self.assertTrue(res2["uninstalled"][0]["changed"])

        # 3) 拒绝路径穿越
        with self.assertRaises(ValueError):
            sync.delete_repo_skills(["../escape"], config=self.config)


if __name__ == "__main__":
    unittest.main()
