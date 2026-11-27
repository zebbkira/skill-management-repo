from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from skillmgr.git_ops import (
    commit_and_push,
    commit_and_push_detailed,
    git_pull_detailed,
    sanitize_git_output,
)
from skillmgr.sync_history import SyncErrorDetail, SyncRecord


def completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        ["git"], returncode, stdout=stdout, stderr=stderr
    )


def sync_record(
    operation: str = "pull",
    status: str = "success",
    stage: str = "complete",
    message: str = "ok",
) -> SyncRecord:
    error = None
    if status == "error":
        error = SyncErrorDetail(stage=stage, exit_code=1, detail=message)
    return SyncRecord(
        operation=operation,
        status=status,
        stage=stage,
        started_at="2026-08-09T00:00:00+00:00",
        finished_at="2026-08-09T00:00:01+00:00",
        branch="main",
        message=message,
        error=error,
    )


class CommitAndPushIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.remote = self.root / "remote.git"
        self.local = self.root / "local"
        self.other = self.root / "other"

        self.git("init", "--bare", str(self.remote), cwd=self.root)
        self.git("clone", str(self.remote), str(self.local), cwd=self.root)
        self.configure_user(self.local)
        self.write(self.local / "seed.txt", "seed\n")
        self.commit_all(self.local, "initial")
        self.git("branch", "-M", "main", cwd=self.local)
        self.git("push", "-u", "origin", "main", cwd=self.local)

        self.git(
            "clone", "--branch", "main", str(self.remote), str(self.other),
            cwd=self.root,
        )
        self.configure_user(self.other)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    @staticmethod
    def git(*args: str, cwd: Path) -> str:
        result = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True,
            encoding="utf-8", check=True,
        )
        return result.stdout.strip()

    def configure_user(self, repo: Path) -> None:
        self.git("config", "user.name", "Skill Manager Test", cwd=repo)
        self.git("config", "user.email", "skillmgr@example.invalid", cwd=repo)

    @staticmethod
    def write(path: Path, content: str) -> None:
        path.write_text(content, encoding="utf-8")

    def commit_all(self, repo: Path, message: str) -> None:
        self.git("add", "-A", cwd=repo)
        self.git("commit", "-m", message, cwd=repo)

    def remote_files(self) -> set[str]:
        output = self.git(
            "--git-dir", str(self.remote), "ls-tree", "-r", "--name-only", "main",
            cwd=self.root,
        )
        return set(output.splitlines())

    def test_pushes_clean_local_commit_after_rebasing_remote_change(self) -> None:
        self.write(self.local / "local.txt", "local\n")
        self.commit_all(self.local, "local change")

        self.write(self.other / "remote.txt", "remote\n")
        self.commit_all(self.other, "remote change")
        self.git("push", "origin", "main", cwd=self.other)

        ok, message = commit_and_push("unused", path=self.local)

        self.assertTrue(ok, message)
        self.assertEqual(
            {"local.txt", "remote.txt", "seed.txt"}, self.remote_files()
        )

    def test_commits_worktree_change_before_rebasing_and_pushing(self) -> None:
        self.write(self.other / "remote.txt", "remote\n")
        self.commit_all(self.other, "remote change")
        self.git("push", "origin", "main", cwd=self.other)
        self.write(self.local / "working.txt", "working\n")

        ok, message = commit_and_push("working change", path=self.local)

        self.assertTrue(ok, message)
        self.assertEqual(
            {"remote.txt", "seed.txt", "working.txt"}, self.remote_files()
        )

    def test_detailed_pull_reports_added_and_modified_files(self) -> None:
        self.write(self.other / "added.txt", "added\n")
        self.write(self.other / "seed.txt", "changed\n")
        self.commit_all(self.other, "remote details")
        self.git("push", "origin", "main", cwd=self.other)

        record = git_pull_detailed(path=self.local, device_id="test-device")

        self.assertEqual("success", record.status)
        self.assertEqual("complete", record.stage)
        self.assertEqual("test-device", record.device_id)
        self.assertEqual(1, record.summary.commits)
        self.assertEqual(
            {("A", "added.txt"), ("M", "seed.txt")},
            {(item.status, item.path) for item in record.files},
        )

    def test_detailed_pull_reports_deleted_and_renamed_files(self) -> None:
        self.write(self.other / "removed.txt", "remove me\n")
        self.commit_all(self.other, "add removable file")
        self.git("push", "origin", "main", cwd=self.other)
        self.git("pull", "origin", "main", cwd=self.local)
        (self.other / "removed.txt").unlink()
        self.git("mv", "seed.txt", "renamed.txt", cwd=self.other)
        self.commit_all(self.other, "delete and rename")
        self.git("push", "origin", "main", cwd=self.other)

        record = git_pull_detailed(path=self.local)

        self.assertEqual("success", record.status)
        self.assertEqual(1, record.summary.deleted)
        self.assertEqual(1, record.summary.renamed)
        self.assertIn(("D", "removed.txt", None), {
            (item.status, item.path, item.old_path) for item in record.files
        })
        self.assertIn(("R", "renamed.txt", "seed.txt"), {
            (item.status, item.path, item.old_path) for item in record.files
        })

    def test_detailed_pull_reports_no_changes_when_current(self) -> None:
        record = git_pull_detailed(path=self.local)

        self.assertEqual("success", record.status)
        self.assertEqual(0, record.summary.commits)
        self.assertEqual([], record.files)
        self.assertIn("已经是最新", record.message)

    def test_detailed_push_reports_uploaded_commit_and_files(self) -> None:
        self.write(self.local / "working.txt", "working\n")

        record = commit_and_push_detailed("working change", path=self.local)

        self.assertEqual("success", record.status)
        self.assertEqual("complete", record.stage)
        self.assertEqual(1, record.summary.commits)
        self.assertEqual(
            [("A", "working.txt")],
            [(item.status, item.path) for item in record.files],
        )
        self.assertIn("working.txt", self.remote_files())

    def test_detailed_push_reports_no_changes_when_current(self) -> None:
        record = commit_and_push_detailed("unused", path=self.local)

        self.assertEqual("success", record.status)
        self.assertEqual(0, record.summary.commits)
        self.assertEqual([], record.files)
        self.assertIn("远端已是最新", record.message)

    def test_detailed_push_skips_empty_commit_for_dirty_nested_repo(self) -> None:
        nested = self.local / "skills" / "nested-skill"
        nested.mkdir(parents=True)
        self.git("init", cwd=nested)
        self.configure_user(nested)
        self.write(nested / "README.md", "nested skill\n")
        self.commit_all(nested, "initial nested skill")
        self.commit_all(self.local, "track nested skill")
        self.git("push", "origin", "main", cwd=self.local)

        self.write(self.local / "ahead.txt", "publish me\n")
        self.commit_all(self.local, "local commit to publish")
        self.write(nested / "skill.yaml", "name: nested-skill\n")

        record = commit_and_push_detailed("unused", path=self.local)

        self.assertEqual("success", record.status, record.message)
        self.assertIn("ahead.txt", self.remote_files())
        self.assertEqual("?? skill.yaml", self.git("status", "--short", cwd=nested))


class GitOutputSanitizationTests(unittest.TestCase):
    def test_sanitizes_credentials_and_secret_values(self) -> None:
        raw = (
            "fatal: https://user:abc123@example.com/repo.git "
            "token=abc access_token: def password=ghi secret: jkl"
        )

        cleaned = sanitize_git_output(raw)

        for secret in ("abc123", "abc", "def", "ghi", "jkl"):
            self.assertNotIn(secret, cleaned)
        self.assertIn("https://***@example.com/repo.git", cleaned)


class DetailedFailureStageTests(unittest.TestCase):
    @patch("skillmgr.git_ops._run_git")
    def test_add_failure_reports_stage_and_sanitized_detail(self, run_git) -> None:
        run_git.side_effect = [
            completed(stdout="a" * 40),
            completed(stdout=" M secret.txt\n"),
            completed(returncode=1, stderr="token=private denied"),
            completed(stdout="a" * 40),
        ]

        record = commit_and_push_detailed("change")

        self.assertEqual("error", record.status)
        self.assertEqual("add", record.stage)
        self.assertEqual(1, record.error.exit_code)
        self.assertNotIn("private", record.error.detail)

    @patch("skillmgr.git_ops._run_git")
    def test_commit_failure_reports_stage(self, run_git) -> None:
        run_git.side_effect = [
            completed(stdout="a" * 40),
            completed(stdout=" M file.txt\n"),
            completed(),
            completed(returncode=1),
            completed(returncode=1, stderr="identity missing"),
            completed(stdout="a" * 40),
        ]

        record = commit_and_push_detailed("change")

        self.assertEqual("commit", record.stage)
        self.assertIn("identity missing", record.error.detail)

    @patch("skillmgr.git_ops._run_git")
    def test_pull_conflict_is_classified_as_rebase(self, run_git) -> None:
        run_git.side_effect = [
            completed(stdout="a" * 40),
            completed(returncode=1, stderr="CONFLICT: could not apply commit"),
            completed(stdout="b" * 40),
        ]

        record = git_pull_detailed()

        self.assertEqual("rebase", record.stage)
        self.assertEqual(1, record.error.exit_code)

    @patch("skillmgr.git_ops._run_git")
    @patch(
        "skillmgr.git_ops._outgoing_details",
        return_value=("a" * 40, "b" * 40, [], []),
    )
    @patch(
        "skillmgr.git_ops.git_pull_detailed",
        return_value=sync_record(operation="pull"),
    )
    @patch("skillmgr.git_ops._head", return_value="b" * 40)
    def test_push_failure_reports_stage(
        self, _head, _pull, _details, run_git
    ) -> None:
        run_git.side_effect = [
            completed(stdout=""),
            completed(returncode=1, stderr="permission denied"),
        ]

        record = commit_and_push_detailed("unused")

        self.assertEqual("push", record.stage)
        self.assertEqual(1, record.error.exit_code)
        self.assertIn("permission denied", record.error.detail)

    @patch(
        "skillmgr.git_ops._outgoing_details",
        return_value=("a" * 40, "b" * 40, [], []),
    )
    @patch(
        "skillmgr.git_ops.git_pull_detailed",
        return_value=sync_record(
            operation="pull", status="error", stage="rebase", message="conflict"
        ),
    )
    @patch("skillmgr.git_ops._run_git", return_value=completed(stdout=""))
    @patch("skillmgr.git_ops._head", return_value="b" * 40)
    def test_push_preserves_pull_rebase_stage(
        self, _head, _run_git, _pull, _details
    ) -> None:
        record = commit_and_push_detailed("unused")

        self.assertEqual("error", record.status)
        self.assertEqual("rebase", record.stage)


class CommitAndPushOrchestrationTests(unittest.TestCase):
    @patch("skillmgr.git_ops.git_push", return_value=(True, "up to date"))
    @patch("skillmgr.git_ops.git_pull", return_value=(True, "up to date"))
    @patch("skillmgr.git_ops.has_changes", return_value=False)
    def test_fully_synced_push_still_checks_remote_and_pushes(
        self, _has_changes, git_pull, git_push
    ) -> None:
        ok, message = commit_and_push("unused")

        self.assertTrue(ok, message)
        git_pull.assert_called_once()
        git_push.assert_called_once()

    @patch("skillmgr.git_ops.git_push")
    @patch("skillmgr.git_ops.git_pull")
    @patch("skillmgr.git_ops.git_commit", return_value=(False, "commit called"))
    @patch("skillmgr.git_ops.git_add_all", return_value=False)
    @patch("skillmgr.git_ops.has_changes", return_value=True)
    def test_add_failure_stops_before_commit_pull_and_push(
        self, _has_changes, _git_add_all, git_commit, git_pull, git_push
    ) -> None:
        result = commit_and_push("change")

        self.assertEqual((False, "添加失败: git add -A 执行失败"), result)
        git_commit.assert_not_called()
        git_pull.assert_not_called()
        git_push.assert_not_called()

    @patch("skillmgr.git_ops.git_push")
    @patch("skillmgr.git_ops.git_pull", return_value=(False, "conflict"))
    @patch("skillmgr.git_ops.has_changes", return_value=False)
    def test_pull_failure_stops_before_push(
        self, _has_changes, _git_pull, git_push
    ) -> None:
        result = commit_and_push("unused")

        self.assertEqual((False, "拉取失败: conflict"), result)
        git_push.assert_not_called()


if __name__ == "__main__":
    unittest.main()
