"""MiMo Code Agent 适配器"""

from skillmgr.adapters.base import AgentAdapter
from skillmgr.models import Skill


class MimocodeAdapter(AgentAdapter):
    agent_name = "mimocode"
    default_skill_path = "~/.config/mimocode/skills"
    skill_file_ext = ".md"

    def transform_content(self, skill: Skill) -> str:
        """MiMo Code 使用标准 markdown 格式，原样输出 skill 内容"""
        return skill.content
