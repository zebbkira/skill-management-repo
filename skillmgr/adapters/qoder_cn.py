"""Qoder CN (国内版) Agent 适配器"""

from skillmgr.adapters.base import AgentAdapter
from skillmgr.models import Skill


class QoderCnAdapter(AgentAdapter):
    agent_name = "qoder-cn"
    default_skill_path = "~/.qoder-cn/skills"
    skill_file_ext = ".md"

    def transform_content(self, skill: Skill) -> str:
        """Qoder CN 直接使用原始 markdown 内容"""
        return skill.content
