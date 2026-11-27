"""Hermes Agent 适配器"""

from skillmgr.adapters.base import AgentAdapter
from skillmgr.models import Skill


class HermesAdapter(AgentAdapter):
    agent_name = "hermes"
    default_skill_path = "~/.hermes/skills"
    skill_file_ext = ".md"

    def transform_content(self, skill: Skill) -> str:
        """Hermes 直接使用原始 markdown 内容"""
        return skill.content
