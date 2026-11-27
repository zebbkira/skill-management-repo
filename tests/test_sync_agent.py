"""以 Agent 为视角的管理操作（update_agent_skills / mirror_agent 等）单测"""

from __future__ import annotations

from unittest import TestCase
from unittest.mock import patch

from skillmgr.models import AgentConfig, AppConfig, SkillMeta
from skillmgr.sync import (
    agent_installed_skills,
    mirror_agent,
    require_enabled_agent,
    update_agent_skills,
)


def make_config() -> AppConfig:
    return AppConfig(
        agents={
            "zcode": AgentConfig(enabled=True, skill_path="~/.zcode/skills"),
            "codex": AgentConfig(enabled=True, skill_path="~/.codex/skills"),
            "trae": AgentConfig(enabled=False, skill_path="~/.trae/skills"),
        }
    )


class RequireEnabledAgentTests(TestCase):
    def test_unknown_agent_raises(self):
        with self.assertRaises(ValueError) as ctx:
            require_enabled_agent("nope", make_config())
        self.assertIn("未知 Agent", str(ctx.exception))

    def test_disabled_agent_raises_with_hint(self):
        with self.assertRaises(ValueError) as ctx:
            require_enabled_agent("trae", make_config())
        self.assertIn("未启用", str(ctx.exception))

    def test_enabled_agent_returns_config(self):
        conf = require_enabled_agent("zcode", make_config())
        self.assertEqual("~/.zcode/skills", conf.skill_path)


class AgentInstalledSkillsTests(TestCase):
    @patch("skillmgr.sync.get_adapter")
    def test_lists_skills_via_adapter(self, get_adapter):
        # sync.py 里是 get_adapter(name)()，两层调用
        adapter = get_adapter.return_value.return_value
        adapter.list_installed_skills.return_value = ["a", "b"]

        result = agent_installed_skills("zcode", make_config())

        self.assertEqual(["a", "b"], result)
        target_dir = adapter.list_installed_skills.call_args[0][0]
        self.assertFalse(str(target_dir).startswith("~"))  # 已做 expanduser 解析

    @patch("skillmgr.sync.get_adapter")
    def test_disabled_agent_raises(self, _get_adapter):
        with self.assertRaises(ValueError):
            agent_installed_skills("trae", make_config())


class UpdateAgentSkillsTests(TestCase):
    @patch("skillmgr.sync.deploy_skill_to_agent")
    @patch("skillmgr.sync.agent_installed_skills", return_value=["demo", "orphan"])
    @patch("skillmgr.sync.list_skills", return_value=[SkillMeta(name="demo")])
    def test_update_all_updates_repo_skills_and_skips_orphans(
        self, _list_skills, _installed, deploy
    ):
        deploy.return_value = (True, "已部署 'demo' → zcode")

        config = make_config()
        results = update_agent_skills("zcode", None, config)

        deploy.assert_called_once_with("demo", "zcode", config)
        self.assertEqual(2, len(results))
        self.assertEqual(("demo", True, "已部署 'demo' → zcode"), results[0])
        # 仓库外 skill 被跳过并注明
        self.assertEqual("orphan", results[1][0])
        self.assertFalse(results[1][1])
        self.assertIn("不在中心仓库", results[1][2])

    @patch("skillmgr.sync.deploy_skill_to_agent")
    @patch("skillmgr.sync.agent_installed_skills", return_value=["demo"])
    @patch("skillmgr.sync.list_skills", return_value=[SkillMeta(name="demo")])
    def test_update_specified_not_installed_deploys_anyway(
        self, _list_skills, _installed, deploy
    ):
        deploy.return_value = (True, "deployed")

        results = update_agent_skills("zcode", ["demo"], make_config())

        self.assertEqual(1, len(results))
        deploy.assert_called_once()

    @patch("skillmgr.sync.list_skills", return_value=[SkillMeta(name="demo")])
    def test_update_unknown_skill_raises(self, _list_skills):
        with self.assertRaises(ValueError) as ctx:
            update_agent_skills("zcode", ["ghost"], make_config())
        self.assertIn("不存在于中心仓库", str(ctx.exception))


class MirrorAgentTests(TestCase):
    @patch("skillmgr.sync.uninstall_skill_from_agent")
    @patch("skillmgr.sync.deploy_skill_to_agent")
    @patch("skillmgr.sync.agent_installed_skills")
    @patch("skillmgr.sync.list_skills", return_value=[SkillMeta(name="a"), SkillMeta(name="b")])
    def test_mirror_deploys_missing_and_prunes_extras(
        self, _list_skills, installed, deploy, uninstall
    ):
        config = make_config()
        installed.side_effect = lambda agent, cfg=None: {
            "codex": ["a", "b", "orphan"],   # 来源：a/b 在仓库，orphan 不在
            "zcode": ["b", "extra"],         # 目标：b 已装，extra 待 prune
        }[agent]
        deploy.return_value = (True, "deployed")
        uninstall.return_value = (True, "uninstalled")

        result = mirror_agent("codex", "zcode", prune=True, config=config)

        # 只部署 a（b 已装、orphan 不在仓库）
        self.assertEqual(["a"], [s for s, _, _ in result["installed"]])
        # prune 卸载 extra
        self.assertEqual(["extra"], [s for s, _, _ in result["uninstalled"]])
        # orphan 被跳过
        self.assertEqual(["orphan"], result["skipped"])

    @patch("skillmgr.sync.deploy_skill_to_agent")
    @patch("skillmgr.sync.agent_installed_skills", return_value=["a"])
    @patch("skillmgr.sync.list_skills", return_value=[SkillMeta(name="a")])
    def test_mirror_without_prune_keeps_extras(
        self, _list_skills, installed, deploy
    ):
        config = make_config()
        installed.side_effect = lambda agent, cfg=None: {
            "codex": ["a"], "zcode": ["a", "extra"],
        }[agent]
        deploy.return_value = (True, "deployed")

        result = mirror_agent("codex", "zcode", prune=False, config=config)

        self.assertEqual([], result["installed"])  # a 已在目标
        self.assertEqual([], result["uninstalled"])  # 不 prune
        self.assertEqual([], result["skipped"])

    @patch("skillmgr.sync.agent_installed_skills", return_value=[])
    @patch("skillmgr.sync.list_skills", return_value=[])
    def test_mirror_disabled_source_raises(self, _list_skills, _installed):
        with self.assertRaises(ValueError):
            mirror_agent("trae", "zcode", config=make_config())


if __name__ == "__main__":
    import unittest

    unittest.main()
