from __future__ import annotations

from datetime import datetime
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from fastapi import HTTPException

from skillmgr.models import AppConfig, DeviceConfig, SkillMeta
from skillmgr.sync_history import SyncRecord
from skillmgr.web.api import (
    _serialize_skills,
    _validate_history_limit,
    api_agent_mirror,
    api_agent_skills,
    api_agent_update,
    api_delete_skill,
    api_delete_skills,
    api_diff,
    api_fork_diff,
    api_list_forks,
    api_list_skills,
    api_overview,
    api_patch_skill_source,
    api_pull,
    api_push,
    api_resolve,
    api_resolve_fork,
    api_scan_apply,
    api_scan_ignore,
    api_scan_inspect,
    api_scan_preview,
    api_sync_history,
    api_uninstall,
    api_upstream_apply,
    api_upstream_cache,
    api_upstream_check,
    api_upstream_pin,
    api_upstream_preview,
    api_usage,
    api_usage_cleanup,
)
from skillmgr.web.api import (
    AgentMirrorRequest,
    AgentUpdateRequest,
    BulkCleanupItem,
    BulkCleanupRequest,
    DeleteRepoSkillsRequest,
    ResolveForkRequest,
    ResolveSkillRequest,
    ScanApplyItem,
    ScanApplyRequest,
    ScanIgnoreRequest,
    SkillSourcePatch,
    UninstallRequest,
    UpstreamCheckRequest,
    UpstreamPinRequest,
)


def make_record(
    operation: str = "pull",
    status: str = "success",
    stage: str = "complete",
) -> SyncRecord:
    now = datetime.now().astimezone().isoformat()
    return SyncRecord(
        operation=operation,
        status=status,
        stage=stage,
        started_at=now,
        finished_at=now,
        branch="main",
        message="ok" if status == "success" else "failed",
    )


class WebApiTests(IsolatedAsyncioTestCase):
    @patch(
        "skillmgr.web.api.get_skill_last_updates",
        return_value={"demo": "2026-08-09T12:00:00+08:00"},
    )
    @patch("skillmgr.web.api.list_skills")
    async def test_list_skills_adds_git_timestamp(self, list_skills, _updates):
        list_skills.return_value = [SkillMeta(name="demo")]

        result = await api_list_skills()

        self.assertEqual(
            "2026-08-09T12:00:00+08:00",
            result[0]["last_updated_at"],
        )

    @patch("skillmgr.web.api.get_skill_last_updates", return_value={"demo": None})
    def test_serializer_marks_uncommitted_skill_with_null(self, _updates):
        result = _serialize_skills([SkillMeta(name="demo")])

        self.assertIsNone(result[0]["last_updated_at"])

    @patch(
        "skillmgr.web.api.get_skill_last_updates",
        return_value={"demo": "2026-08-09T12:00:00+08:00"},
    )
    @patch("skillmgr.web.api.get_sync_status", return_value=([], []))
    @patch("skillmgr.web.api.load_all_device_reports", return_value=[])
    @patch("skillmgr.web.api.list_skills", return_value=[SkillMeta(name="demo")])
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_overview_uses_same_skill_serializer(
        self, _config, _skills, _devices, _status, _updates
    ):
        result = await api_overview()

        self.assertEqual(
            "2026-08-09T12:00:00+08:00",
            result["skills"][0]["last_updated_at"],
        )

    @patch("skillmgr.web.api.append_sync_record", return_value=None)
    @patch("skillmgr.web.api.git_pull_detailed")
    @patch("skillmgr.web.api.load_config")
    async def test_pull_returns_and_persists_record(
        self, load_config, pull, append
    ):
        load_config.return_value = AppConfig(device=DeviceConfig(id="test"))
        pull.return_value = make_record(operation="pull", status="success")

        result = await api_pull()

        self.assertTrue(result["success"])
        self.assertEqual("pull", result["record"]["operation"])
        append.assert_called_once_with(pull.return_value)

    @patch("skillmgr.web.api.append_sync_record", return_value=None)
    @patch("skillmgr.web.api.commit_and_push_detailed")
    @patch("skillmgr.web.api.load_config")
    async def test_push_failure_is_still_persisted(
        self, load_config, push, append
    ):
        load_config.return_value = AppConfig(device=DeviceConfig(id="test"))
        push.return_value = make_record(
            operation="push", status="error", stage="push"
        )

        result = await api_push()

        self.assertFalse(result["success"])
        self.assertEqual("push", result["record"]["stage"])
        append.assert_called_once_with(push.return_value)

    @patch(
        "skillmgr.web.api.append_sync_record",
        return_value="记录保存失败: denied",
    )
    @patch("skillmgr.web.api.git_pull_detailed")
    @patch("skillmgr.web.api.load_config")
    async def test_history_save_warning_does_not_change_git_success(
        self, load_config, pull, _append
    ):
        load_config.return_value = AppConfig(device=DeviceConfig(id="test"))
        pull.return_value = make_record()

        result = await api_pull()

        self.assertTrue(result["success"])
        self.assertIn("记录保存失败", result["record"]["warning"])

    def test_history_limit_rejects_values_outside_one_to_fifty(self):
        for value in (0, 51):
            with self.subTest(value=value), self.assertRaises(HTTPException) as caught:
                _validate_history_limit(value)
            self.assertEqual(422, caught.exception.status_code)

    @patch(
        "skillmgr.web.api.load_sync_history",
        return_value=([], "同步记录文件已损坏"),
    )
    async def test_history_warning_is_returned(self, _load):
        result = await api_sync_history(limit=50)

        self.assertEqual([], result["records"])
        self.assertEqual("同步记录文件已损坏", result["warning"])


class AgentViewApiTests(IsolatedAsyncioTestCase):
    @patch("skillmgr.web.api.update_agent_skills")
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_agent_update_passes_outdated_only_scope(self, config, update):
        update.return_value = [("demo", False, "双端冲突，已跳过保护")]

        result = await api_agent_update(
            "codex", AgentUpdateRequest(skill_names=["demo"], outdated_only=True)
        )

        update.assert_called_once_with("codex", ["demo"], config.return_value, force=False, outdated_only=True)
        self.assertEqual(1, result["protected_skipped"])
        self.assertFalse(result["results"][0]["changed"])

    @patch("skillmgr.web.api.update_agent_skills")
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_agent_update_returns_results(self, _config, update):
        update.return_value = [
            ("demo", True, "已部署"),
            ("orphan", False, "不在中心仓库，跳过"),
        ]

        result = await api_agent_update("zcode", AgentUpdateRequest())

        update.assert_called_once_with("zcode", None, _config.return_value)
        self.assertTrue(result["success"])
        self.assertEqual(2, len(result["results"]))
        self.assertEqual(1, sum(1 for r in result["results"] if r["changed"]))

    @patch("skillmgr.web.api.update_agent_skills", side_effect=ValueError("Agent 'x' 未启用"))
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_agent_update_disabled_agent_is_400(self, _config, _update):
        with self.assertRaises(HTTPException) as caught:
            await api_agent_update("x", AgentUpdateRequest(skill_names=["demo"]))
        self.assertEqual(400, caught.exception.status_code)

    @patch("skillmgr.web.api.mirror_agent")
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_agent_mirror_returns_summary(self, _config, mirror):
        mirror.return_value = {
            "installed": [("demo", True, "ok")],
            "uninstalled": [("extra", True, "ok")],
            "skipped": ["orphan"],
        }

        result = await api_agent_mirror(
            "zcode", AgentMirrorRequest(source_agent="codex", prune=True)
        )

        mirror.assert_called_once_with(
            "codex", "zcode", prune=True, config=_config.return_value
        )
        self.assertTrue(result["success"])
        self.assertIn("部署 1", result["message"])
        self.assertEqual(["orphan"], result["skipped"])

    @patch("skillmgr.web.api.mirror_agent", side_effect=ValueError("Agent 'x' 未启用"))
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_agent_mirror_disabled_agent_is_400(self, _config, _mirror):
        with self.assertRaises(HTTPException) as caught:
            await api_agent_mirror("x", AgentMirrorRequest(source_agent="codex"))
        self.assertEqual(400, caught.exception.status_code)

    @patch("skillmgr.web.api.agent_installed_skills", return_value=["demo", "orphan"])
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_agent_skills_lists_installed(self, _config, _installed):
        result = await api_agent_skills("zcode")

        self.assertEqual("zcode", result["agent"])
        self.assertEqual(["demo", "orphan"], result["installed_skills"])

    @patch(
        "skillmgr.web.api.uninstall_skill_from_agent",
        side_effect=[(True, "已卸载 a"), (True, "已卸载 b")],
    )
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_uninstall_accepts_skill_names_batch(self, _config, uninstall):
        result = await api_uninstall(
            UninstallRequest(agent_name="zcode", skill_names=["a", "b"])
        )

        self.assertEqual(2, uninstall.call_count)
        self.assertTrue(result["success"])
        self.assertEqual(2, len(result["results"]))
        self.assertEqual("已从 zcode 卸载 2/2 个 skill", result["message"])

    @patch("skillmgr.web.api.uninstall_skill_from_agent")
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_uninstall_without_names_is_400(self, _config, _uninstall):
        with self.assertRaises(HTTPException) as caught:
            await api_uninstall(UninstallRequest(agent_name="zcode"))
        self.assertEqual(400, caught.exception.status_code)


class ReviewAndForkApiTests(IsolatedAsyncioTestCase):
    @patch("skillmgr.web.api.diff_agent_skill")
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_diff_endpoint_returns_payload(self, _config, diff_fn):
        diff_fn.return_value = {"skill_name": "demo", "agent_name": "zcode", "status": "modified", "files": []}
        result = await api_diff("demo", "zcode")
        self.assertEqual("modified", result["status"])
        diff_fn.assert_called_once_with("demo", "zcode", _config.return_value)

    @patch("skillmgr.web.api.diff_agent_skill", side_effect=ValueError("Skill 'x' 不存在"))
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_diff_endpoint_error_is_400(self, _config, _diff_fn):
        with self.assertRaises(HTTPException) as caught:
            await api_diff("x", "zcode")
        self.assertEqual(400, caught.exception.status_code)

    @patch("skillmgr.web.api.resolve_agent_skill")
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_resolve_endpoint_dispatches_action(self, _config, resolve_fn):
        resolve_fn.return_value = {"success": True, "action": "use_local", "status": "installed"}
        result = await api_resolve(ResolveSkillRequest(skill_name="demo", agent_name="zcode", action="use_local"))
        self.assertTrue(result["success"])
        resolve_fn.assert_called_once_with("demo", "zcode", "use_local", _config.return_value)

    @patch("skillmgr.web.api.list_skill_forks", return_value=[{"fork_name": "demo-home-desktop", "base_name": "demo"}])
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_list_forks_endpoint(self, _config, _list_forks):
        result = await api_list_forks()
        self.assertEqual(1, len(result["forks"]))

    @patch("skillmgr.web.api.diff_skill_fork", return_value={"fork_name": "demo-home-desktop", "identical": False})
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_fork_diff_endpoint(self, _config, _diff):
        result = await api_fork_diff("demo-home-desktop")
        self.assertFalse(result["identical"])

    @patch("skillmgr.web.api.resolve_skill_fork", return_value={"success": True, "action": "discard"})
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_resolve_fork_endpoint(self, _config, resolve_fn):
        result = await api_resolve_fork("demo-home-desktop", ResolveForkRequest(action="discard"))
        self.assertTrue(result["success"])
        resolve_fn.assert_called_once_with("demo-home-desktop", "discard", _config.return_value)

    @patch("skillmgr.web.api.preview_scan", return_value={"to_add": [], "to_update": [], "needs_review": [], "ignored_entries": [], "skipped_count": 0, "summary": {}})
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_scan_preview_endpoint(self, _config, preview_fn):
        result = await api_scan_preview()
        self.assertTrue(result["success"])
        preview_fn.assert_called_once_with(_config.return_value)

    @patch("skillmgr.web.api.preview_agent_skill_content", return_value={"skill_name": "demo", "content": "# Demo", "files": ["SKILL.md"], "file_count": 1})
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_scan_inspect_endpoint(self, _config, inspect_fn):
        result = await api_scan_inspect("demo", "claude")
        self.assertEqual("# Demo", result["content"])
        inspect_fn.assert_called_once_with("demo", "claude", _config.return_value)

    @patch("skillmgr.web.api.apply_scan_selection", return_value=[{"name": "demo", "action": "added", "source_agent": "claude"}])
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_scan_apply_endpoint(self, _config, apply_fn):
        req = ScanApplyRequest(items=[ScanApplyItem(name="demo", action="add", source_agent="claude")])
        result = await api_scan_apply(req)
        self.assertTrue(result["success"])
        self.assertEqual(1, result["summary"]["added"])
        apply_fn.assert_called_once()

    async def test_scan_apply_empty_is_400(self):
        with self.assertRaises(HTTPException) as caught:
            await api_scan_apply(ScanApplyRequest(items=[]))
        self.assertEqual(400, caught.exception.status_code)

    @patch("skillmgr.web.api.set_scan_ignored")
    async def test_scan_ignore_endpoint(self, ignore_fn):
        result = await api_scan_ignore(ScanIgnoreRequest(agent_name="claude", skill_name="builtin", ignored=True))
        self.assertTrue(result["success"])
        ignore_fn.assert_called_once_with("claude", "builtin", ignored=True)

    @patch("skillmgr.web.api.load_upstream_cache", return_value={"demo": {"status": "up_to_date"}})
    async def test_upstream_cache_endpoint(self, _cache):
        result = await api_upstream_cache()
        self.assertEqual("up_to_date", result["skills"]["demo"]["status"])

    @patch("skillmgr.web.api.check_upstreams", return_value={"results": {}, "summary": {"total": 0}})
    async def test_upstream_check_endpoint(self, check_fn):
        result = await api_upstream_check(UpstreamCheckRequest(skill_names=["demo"]))
        self.assertTrue(result["success"])
        check_fn.assert_called_once_with(["demo"])

    @patch("skillmgr.web.api.preview_upstream_update", return_value={"skill_name": "demo", "identical": False})
    async def test_upstream_preview_endpoint(self, prev_fn):
        result = await api_upstream_preview("demo", full=True)
        self.assertFalse(result["identical"])
        prev_fn.assert_called_once_with("demo", full=True)

    @patch("skillmgr.web.api.apply_upstream_update", return_value={"success": True, "remote_commit": "abc12345"})
    async def test_upstream_apply_endpoint(self, apply_fn):
        result = await api_upstream_apply("demo")
        self.assertTrue(result["success"])
        apply_fn.assert_called_once_with("demo")

    @patch("skillmgr.web.api.pin_upstream_commit", return_value={"success": True, "commit": "abc12345"})
    async def test_upstream_pin_endpoint(self, pin_fn):
        result = await api_upstream_pin("demo", UpstreamPinRequest(commit="abc12345"))
        self.assertTrue(result["success"])
        pin_fn.assert_called_once_with("demo", "abc12345")

    @patch("skillmgr.web.api.update_skill_source", return_value={"success": True, "source": None})
    async def test_patch_skill_source_manual_clears(self, update_fn):
        result = await api_patch_skill_source("demo", SkillSourcePatch(type="manual"))
        self.assertTrue(result["success"])
        update_fn.assert_called_once_with("demo", None)

    @patch("skillmgr.web.api.analyze_usage", return_value={"summary": {"used_slots": 5}, "agents": [], "by_skill": [], "entries": [], "timeline_30d": []})
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_usage_endpoint(self, _config, usage_fn):
        result = await api_usage(agent="zcode", refresh=True)
        self.assertEqual(5, result["summary"]["used_slots"])
        usage_fn.assert_called_once_with(_config.return_value, force_refresh=True, agent_filter="zcode")

    @patch("skillmgr.web.api.uninstall_skill_from_agent", side_effect=[(True, "ok a"), (True, "ok b")])
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_usage_cleanup_endpoint(self, _config, uninstall_fn):
        req = BulkCleanupRequest(items=[
            BulkCleanupItem(agent_name="zcode", skill_name="a"),
            BulkCleanupItem(agent_name="codex", skill_name="b"),
        ])
        result = await api_usage_cleanup(req)
        self.assertTrue(result["success"])
        self.assertEqual(2, uninstall_fn.call_count)

    async def test_usage_cleanup_empty_is_400(self):
        with self.assertRaises(HTTPException) as caught:
            await api_usage_cleanup(BulkCleanupRequest(items=[]))
        self.assertEqual(400, caught.exception.status_code)

    @patch("skillmgr.web.api.delete_repo_skills", return_value={"success": True, "deleted": ["a", "b"], "not_found": [], "uninstalled": [], "message": "ok"})
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_delete_skills_batch_endpoint(self, _config, delete_fn):
        req = DeleteRepoSkillsRequest(skill_names=["a", "b"], uninstall_from_agents=True)
        result = await api_delete_skills(req)
        self.assertTrue(result["success"])
        delete_fn.assert_called_once_with(["a", "b"], uninstall_from_agents=True, config=_config.return_value)

    async def test_delete_skills_empty_is_400(self):
        with self.assertRaises(HTTPException) as caught:
            await api_delete_skills(DeleteRepoSkillsRequest(skill_names=[]))
        self.assertEqual(400, caught.exception.status_code)

    @patch("skillmgr.web.api.delete_repo_skills", return_value={"success": False, "deleted": [], "not_found": ["ghost"], "uninstalled": [], "message": "not found"})
    @patch("skillmgr.web.api.load_config", return_value=AppConfig())
    async def test_delete_single_skill_not_found_is_404(self, _config, _delete_fn):
        with self.assertRaises(HTTPException) as caught:
            await api_delete_skill("ghost")
        self.assertEqual(404, caught.exception.status_code)


if __name__ == "__main__":
    import unittest

    unittest.main()
