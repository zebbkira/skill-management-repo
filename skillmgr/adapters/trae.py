"""Trae Agent 适配器"""

from skillmgr.adapters.base import AgentAdapter
from skillmgr.models import Skill


class TraeAdapter(AgentAdapter):
    agent_name = "trae"
    default_skill_path = "~/.trae/skills"
    skill_file_ext = ".md"

    def transform_content(self, skill: Skill) -> str:
        """Trae 直接使用原始 markdown 内容"""
        return skill.content
