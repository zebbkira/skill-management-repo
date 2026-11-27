"""ZCode Agent 适配器"""

from skillmgr.adapters.base import AgentAdapter
from skillmgr.models import Skill


class ZCodeAdapter(AgentAdapter):
    agent_name = "zcode"
    default_skill_path = "~/.zcode/skills"
    skill_file_ext = ".md"

    def transform_content(self, skill: Skill) -> str:
        """ZCode 直接使用原始 markdown 内容"""
        return skill.content
