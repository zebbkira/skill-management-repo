"""Codex Agent 适配器"""

from skillmgr.adapters.base import AgentAdapter
from skillmgr.models import Skill


class CodexAdapter(AgentAdapter):
    agent_name = "codex"
    default_skill_path = "~/.codex/skills"
    skill_file_ext = ".md"

    def transform_content(self, skill: Skill) -> str:
        """Codex 直接使用原始 markdown 内容"""
        return skill.content
