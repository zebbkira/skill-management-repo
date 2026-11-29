from pathlib import Path
import unittest


INDEX = Path(__file__).parents[1] / "skillmgr" / "web" / "static" / "index.html"


class DashboardMarkupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html = INDEX.read_text(encoding="utf-8")

    def test_skill_table_renders_git_update_time(self) -> None:
        self.assertIn("最后更新", self.html)
        self.assertIn("formatRelativeTime(s.last_updated_at)", self.html)
        self.assertIn("formatDateTime(s.last_updated_at)", self.html)

    def test_sync_history_has_persistent_entry_points(self) -> None:
        self.assertIn("最近同步", self.html)
        self.assertIn("同步记录", self.html)
        self.assertIn("/api/sync/history", self.html)
        self.assertIn("historyOpen", self.html)

    def test_pull_and_push_share_structured_runner(self) -> None:
        self.assertIn("runSync('pull')", self.html)
        self.assertIn("runSync('push')", self.html)
        self.assertIn("data.record", self.html)

    def test_error_toast_requires_manual_close(self) -> None:
        self.assertIn("closeToast()", self.html)
        self.assertIn("toast.type !== 'error'", self.html)

    def test_agent_view_has_switch_and_actions(self) -> None:
        # 视图切换
        self.assertIn("switchView('skills')", self.html)
        self.assertIn("switchView('agents')", self.html)
        self.assertIn("x-show=\"view==='agents'\"", self.html)
        # 批量装/卸 + 一键更新 + mirror + 已安装优先视图
        self.assertIn("statusFilter: 'installed'", self.html)
        self.assertIn("setAgentStatusFilter(", self.html)
        self.assertIn("agent-context-card", self.html)
        self.assertIn("agent-empty-card", self.html)
        self.assertIn("agentRowClass(", self.html)
        self.assertIn("agentViewInstallSelected()", self.html)
        self.assertIn("agentViewUninstallSelected()", self.html)
        self.assertIn("agentUpdateAll()", self.html)
        self.assertIn("/api/agents/", self.html)

    def test_mirror_modal_has_preview_and_prune(self) -> None:
        self.assertIn("showMirrorModal", self.html)
        self.assertIn("mirrorPreview", self.html)
        self.assertIn("mirrorPrune", self.html)

    def test_review_and_forks_view_has_diff_and_actions(self) -> None:
        self.assertIn("switchView('review')", self.html)
        self.assertIn("x-show=\"view==='review'\"", self.html)
        self.assertIn("openAgentDiff(", self.html)
        self.assertIn("resolveSkill(", self.html)
        self.assertIn("syncSkillOutdated(", self.html)
        self.assertIn("syncAllOutdated()", self.html)
        self.assertIn("reviewFilter==='outdated'", self.html)
        self.assertIn("openForkDiff(", self.html)
        self.assertIn("resolveFork(", self.html)
        self.assertIn("diffModal.open", self.html)
        self.assertIn("/api/diff?", self.html)
        self.assertIn("/api/resolve", self.html)
        self.assertIn("/api/forks", self.html)
        # 宽屏 diff 弹窗样式必须在 .modal 之后定义，避免被 480px 覆盖
        self.assertLess(self.html.index(".modal {"), self.html.index(".modal.modal-diff"))
        self.assertIn("reloadFullDiff()", self.html)
        self.assertIn("diffWrap", self.html)
        self.assertIn("parseSideBySide(", self.html)
        self.assertIn("diffLayout", self.html)
        # Scan & Import 两步人工审核弹窗
        self.assertIn("openScanReview()", self.html)
        self.assertIn("/api/scan/preview", self.html)
        self.assertIn("/api/scan/apply", self.html)
        self.assertIn("/api/scan/ignore", self.html)
        self.assertIn("/api/scan/inspect", self.html)
        self.assertIn("applyScanSelection()", self.html)
        # 上游更新源检查、预览与应用
        self.assertIn("checkAllUpstreams()", self.html)
        self.assertIn("openUpstreamDiff(", self.html)
        self.assertIn("openSourceModal(", self.html)
        self.assertIn("/api/upstream/check", self.html)
        self.assertIn("/api/upstream/cache", self.html)
        # 使用统计图表与一键瘦身 + 新版 App Sidebar 主导航
        self.assertIn("view: 'usage'", self.html)
        self.assertIn("switchView('usage')", self.html)
        self.assertIn("switchView('devices')", self.html)
        self.assertIn("x-show=\"view==='usage'\"", self.html)
        self.assertIn("x-show=\"view==='devices'\"", self.html)
        self.assertIn("sidebar-nav", self.html)
        self.assertIn("概览主页", self.html)
        self.assertIn("设备与节点", self.html)
        self.assertIn("usageDonutSegments", self.html)
        self.assertIn("usageDonutMap", self.html)
        self.assertIn("trend-bars", self.html)
        self.assertIn("/api/usage/cleanup", self.html)
        # 3D Skill 卡片画廊 + SKILL.md 内置阅览 + 经典列表切换
        self.assertIn("skill-deck-stage", self.html)
        self.assertIn("visibleDeckCards", self.html)
        self.assertIn("handleDeckWheel(", self.html)
        self.assertIn("handleDeckKeydown(", self.html)
        self.assertIn("ensureSkillContent(", self.html)
        self.assertIn("setSkillViewMode('cards')", self.html)
        self.assertIn("setSkillViewMode('table')", self.html)
        self.assertIn("openDeleteSkillModal(", self.html)
        self.assertIn("confirmDeleteSkills()", self.html)
        self.assertIn("/api/skills/delete", self.html)
        self.assertIn("deleteSkillModal.open", self.html)
        self.assertIn("runUsageCleanup()", self.html)
        # HTML5 解析器下 <svg> 内不能放 <template x-for>，否则 Alpine 无法渲染子图形
        import re
        for svg_block in re.findall(r"<svg\b[\s\S]*?</svg>", self.html):
            self.assertNotIn("<template", svg_block)


if __name__ == "__main__":
    unittest.main()
