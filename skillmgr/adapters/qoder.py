"""Qoder Agent 适配器"""

from skillmgr.adapters.base import AgentAdapter
from skillmgr.models import Skill


class QoderAdapter(AgentAdapter):
    agent_name = "qoder"
    default_skill_path = "~/.qoder/skills"
    skill_file_ext = ".md"

    def transform_content(self, skill: Skill) -> str:
        """Qoder 使用标准 markdown 格式，原样输出 skill 内容"""
        return skill.content
