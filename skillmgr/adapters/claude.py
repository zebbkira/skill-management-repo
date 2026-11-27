"""Claude Code Agent 适配器"""

from skillmgr.adapters.base import AgentAdapter
from skillmgr.models import Skill


class ClaudeAdapter(AgentAdapter):
    agent_name = "claude"
    default_skill_path = "~/.claude/skills"
    skill_file_ext = ".md"

    def transform_content(self, skill: Skill) -> str:
        """Claude Code 直接使用原始 markdown 内容"""
        return skill.content
