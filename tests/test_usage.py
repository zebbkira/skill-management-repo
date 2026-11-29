"""多 Agent 使用情况只读统计引擎（usage.py）单元测试。"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from skillmgr import registry, usage
from skillmgr.models import AgentConfig, AppConfig, Skill, SkillMeta


class UsageAnalyticsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.skills_dir = self.root / "skills"
        self.skills_dir.mkdir()
        self.cache_file = self.root / ".skillmgr" / "usage-cache.json"

        patchers = [
            patch.object(registry, "SKILLS_DIR", self.skills_dir),
            patch.object(usage, "SKILLS_DIR", self.skills_dir),
            patch.object(usage, "USAGE_CACHE_FILE", self.cache_file),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)

        # 模拟两个中心仓库 skill（其中 video-shotcraft-main 的 frontmatter name 是别名 video-shotcraft）

        registry.save_skill(
            Skill(
                meta=SkillMeta(name="video-shotcraft-main", category="视频"),
                content="---\nname: video-shotcraft\n---\n# Video\n",
            )
        )
        registry.save_skill(
            Skill(
                meta=SkillMeta(name="unused-demo", category="其他"),
                content="---\nname: unused-demo\n---\n# Unused\n",
            )
        )

    def _install_mock_skill(self, agent_skill_dir: Path, name: str, md: str = "# Demo\n"):
        d = agent_skill_dir / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(md, encoding="utf-8")

    def test_zcode_sqlite_alias_merge_and_incremental_cache(self):
        zcode_root = self.root / ".zcode"
        zcode_skills = zcode_root / "skills"
        self._install_mock_skill(zcode_skills, "video-shotcraft-main", "---\nname: video-shotcraft\n---\n# V\n")
        self._install_mock_skill(zcode_skills, "unused-demo")

        db_path = zcode_root / "cli" / "db" / "db.sqlite"
        db_path.parent.mkdir(parents=True)
        now_ms = int(time.time() * 1000)

        conn = sqlite3.connect(str(db_path))
        conn.execute("CREATE TABLE part (id TEXT, message_id TEXT, session_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT, sequence INTEGER)")
        # 1) Skill 工具通过 frontmatter 别名 video-shotcraft 调用（会话 s1）
        p1 = json.dumps({"type": "tool", "tool": "Skill", "state": {"input": {"skill": "video-shotcraft"}}})
        # 2) Read 工具读取 .zcode/skills/video-shotcraft-main/SKILL.md（会话 s2）
        p2 = json.dumps({"type": "tool", "tool": "Read", "state": {"input": {"file_path": "C:\\Users\\x\\.zcode\\skills\\video-shotcraft-main\\SKILL.md"}}})
        # 3) 批量列出 4 个以上目录的噪音命令应被过滤不计入
        p_noise = json.dumps({"type": "tool", "tool": "Bash", "state": {"input": {"command": ".zcode/skills/a/ .zcode/skills/b/ .zcode/skills/c/ .zcode/skills/unused-demo/"}}})
        conn.execute("INSERT INTO part VALUES ('1','m1','s1',?,?,?,1)", (now_ms, now_ms, p1))
        conn.execute("INSERT INTO part VALUES ('2','m2','s2',?,?,?,1)", (now_ms, now_ms, p2))
        conn.execute("INSERT INTO part VALUES ('3','m3','s3',?,?,?,1)", (now_ms, now_ms, p_noise))
        conn.commit()
        conn.close()

        cfg = AppConfig(agents={"zcode": AgentConfig(enabled=True, skill_path=str(zcode_skills))})
        rep = usage.analyze_usage(cfg, cache_file=self.cache_file)

        self.assertEqual(1, rep["summary"]["supported_agents"])
        self.assertEqual(2, rep["summary"]["total_installed_slots"])
        self.assertEqual(1, rep["summary"]["used_slots"])
        self.assertEqual(1, rep["summary"]["unused_slots"])
        self.assertEqual(50.0, rep["summary"]["utilization_rate"])

        entries = {(e["agent"], e["skill_name"]): e for e in rep["entries"]}
        # 别名 video-shotcraft 与目录路径 video-shotcraft-main 成功合并为 2 个会话、2 次调用
        vs = entries[("zcode", "video-shotcraft-main")]
        self.assertEqual(2, vs["sessions"])
        self.assertEqual(2, vs["calls"])
        self.assertEqual("active", vs["bucket"])

        # 噪音命令未污染 unused-demo
        un = entries[("zcode", "unused-demo")]
        self.assertEqual(0, un["calls"])
        self.assertEqual("unused", un["bucket"])

        # 二次调用命中增量缓存，不再重复解析 SQLite
        with patch.object(usage, "_parse_zcode_sqlite", side_effect=AssertionError("should use cache")):
            rep2 = usage.analyze_usage(cfg, cache_file=self.cache_file)
            self.assertEqual(1, rep2["summary"]["used_slots"])

    def test_claude_workbuddy_codex_qwenpaw_parsers(self):
        # 构造最小模拟日志文件测试 4 类 JSONL 解析器
        now_iso = "2026-11-26T10:00:00Z"

        # 1. Claude / Qoder JSONL
        c_file = self.root / "claude.jsonl"
        c_file.write_text(
            json.dumps({
                "sessionId": "cs1",
                "timestamp": now_iso,
                "message": {"content": [{"type": "tool_use", "name": "Skill", "input": {"skill": "brand-guidelines"}}]},
            }) + "\n",
            encoding="utf-8",
        )
        c_res = usage._parse_claude_style_jsonl(c_file, usage.re.compile(r"\.claude[/\\]+skills[/\\]+([A-Za-z0-9_.-]+)", usage.re.I))
        self.assertEqual(1, c_res["brand-guidelines"]["calls"])

        # 2. WorkBuddy function_call JSONL
        wb_file = self.root / "wb.jsonl"
        wb_file.write_text(
            json.dumps({
                "type": "function_call",
                "sessionId": "w1",
                "timestamp": 1795600000000,
                "name": "read_file",
                "arguments": json.dumps({"path": "C:/Users/a/.workbuddy/skills/deep-research/SKILL.md"}),
            }) + "\n",
            encoding="utf-8",
        )
        wb_res = usage._parse_workbuddy_jsonl(wb_file, usage.re.compile(r"\.workbuddy[/\\]+skills[/\\]+([A-Za-z0-9_.-]+)", usage.re.I))
        self.assertEqual(1, wb_res["deep-research"]["calls"])

        # 3. Codex response_item JSONL
        cx_file = self.root / "cx.jsonl"
        cx_file.write_text(
            json.dumps({"type": "session_meta", "payload": {"id": "cx-1"}}) + "\n"
            + json.dumps({
                "type": "response_item",
                "timestamp": now_iso,
                "payload": {"type": "function_call", "name": "exec", "arguments": json.dumps({"cmd": "cat ~/.codex/skills/code-reviewer/SKILL.md"})},
            }) + "\n",
            encoding="utf-8",
        )
        cx_res = usage._parse_codex_session_file(cx_file, usage.re.compile(r"\.codex[/\\]+skills[/\\]+([A-Za-z0-9_.-]+)", usage.re.I))
        self.assertEqual(1, cx_res["code-reviewer"]["calls"])

        # 4. QwenPaw JSONL
        qp_dir = self.root / "ws" / "default" / "dialog"
        qp_dir.mkdir(parents=True)
        qp_file = qp_dir / "2026-11-26.jsonl"
        qp_file.write_text(
            json.dumps({
                "timestamp": now_iso,
                "content": [{"type": "tool_use", "name": "read_file", "input": {"path": "E:/MyCoPaw/active_skills/tavily-search/SKILL.md"}}],
            }) + "\n",
            encoding="utf-8",
        )
        qp_res = usage._parse_qwenpaw_jsonl(qp_file, usage.re.compile(r"(?:active_skills|skills)[/\\]+([A-Za-z0-9_.-]+)", usage.re.I))
        self.assertEqual(1, qp_res["tavily-search"]["calls"])

    def test_antigravity_top_level_tool_calls_and_skill_roots(self):
        demo_home = self.root / "demo-home"
        default_root = demo_home / ".gemini" / "config" / "skills"
        custom_root = self.root / "agent" / "config" / "skills"
        transcript = demo_home / ".gemini" / "antigravity" / "brain" / "conv-123" / ".system_generated" / "logs" / "transcript.jsonl"
        transcript.parent.mkdir(parents=True)
        transcript.write_text(
            json.dumps({
                "type": "PLANNER_RESPONSE",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": str(default_root / "default-demo" / "SKILL.md")}},
                    {"name": "run_command", "args": {"CommandLine": f'cat "{custom_root / "custom-demo" / "SKILL.md"}"'}},
                    {"name": "read_file", "args": {"Path": str(self.skills_dir / "unused-demo" / "SKILL.md")}},
                    {"name": "read_file", "args": {"Path": str(self.root / "other" / "config" / "skills" / "wrong-root" / "SKILL.md")}},
                ],
            }) + "\n",
            encoding="utf-8",
        )
        with patch.object(usage.Path, "home", return_value=demo_home):
            supported, _, sources = usage._discover_agent_log_sources("antigravity", custom_root, AppConfig())
        self.assertTrue(supported)
        self.assertEqual(1, len(sources))
        result = usage._parse_file_by_kind(*sources[0])
        self.assertEqual({"default-demo", "custom-demo"}, set(result))
        for entry in result.values():
            self.assertEqual(1, entry["calls"])
            self.assertEqual(["conv-123"], entry["sessions"])


if __name__ == "__main__":
    unittest.main()
