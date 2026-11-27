from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import skillmgr.skill_history as skill_history
from skillmgr.skill_history import get_skill_last_updates


class SkillHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.repo = Path(self.temp_dir.name)
        self.git("init")
        self.git("config", "user.name", "Skill History Test")
        self.git("config", "user.email", "skill-history@example.invalid")

        self.write("skills/alpha/SKILL.md", "alpha one\n")
        self.git("add", "-A")
        self.git("commit", "-m", "add alpha")

        self.write("skills/beta/SKILL.md", "beta\n")
        self.git("add", "-A")
        self.git("commit", "-m", "add beta")
        self.beta_commit = self.git("rev-parse", "HEAD")

        self.write("skills/alpha/SKILL.md", "alpha two\n")
        self.git("add", "-A")
        self.git("commit", "-m", "update alpha")
        self.alpha_commit = self.git("rev-parse", "HEAD")

        self.write("skills/gamma/SKILL.md", "not committed\n")
        skill_history._cached_scan.cache_clear()

    def tearDown(self) -> None:
        skill_history._cached_scan.cache_clear()
        self.temp_dir.cleanup()

    def git(self, *args: str) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=self.repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        return result.stdout.strip()

    def write(self, relative_path: str, content: str) -> None:
        path = self.repo / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def test_returns_each_skill_last_commit_and_null_for_untracked(self) -> None:
        updates = get_skill_last_updates(["alpha", "beta", "gamma"], path=self.repo)

        self.assertEqual(
            self.git("show", "-s", "--format=%cI", self.alpha_commit),
            updates["alpha"],
        )
        self.assertEqual(
            self.git("show", "-s", "--format=%cI", self.beta_commit),
            updates["beta"],
        )
        self.assertIsNone(updates["gamma"])

    def test_cache_is_reused_until_head_changes(self) -> None:
        with patch(
            "skillmgr.skill_history._scan_history",
            return_value={"alpha": "2026-08-09T00:00:00+00:00"},
        ) as scan:
            first = get_skill_last_updates(["alpha"], path=self.repo)
            second = get_skill_last_updates(["alpha"], path=self.repo)
            self.assertEqual(first, second)
            self.assertEqual(1, scan.call_count)

            self.write("tracked.txt", "new head\n")
            self.git("add", "tracked.txt")
            self.git("commit", "-m", "change head")
            get_skill_last_updates(["alpha"], path=self.repo)
            self.assertEqual(2, scan.call_count)


if __name__ == "__main__":
    unittest.main()
