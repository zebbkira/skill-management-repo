"""QwenPaw Agent 适配器"""

from skillmgr.adapters.base import AgentAdapter
from skillmgr.models import Skill


class QwenpawAdapter(AgentAdapter):
    agent_name = "qwenpaw"
    default_skill_path = "~/.qwenpaw/skills"
    skill_file_ext = ".md"

    def transform_content(self, skill: Skill) -> str:
        """QwenPaw 直接使用原始 markdown 内容"""
        return skill.content
