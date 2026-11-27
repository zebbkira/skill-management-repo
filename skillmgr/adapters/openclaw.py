"""OpenClaw Agent 适配器"""

from skillmgr.adapters.base import AgentAdapter
from skillmgr.models import Skill


class OpenclawAdapter(AgentAdapter):
    agent_name = "openclaw"
    default_skill_path = "~/.openclaw/skills"
    skill_file_ext = ".md"

    def transform_content(self, skill: Skill) -> str:
        """OpenClaw 直接使用原始 markdown 内容"""
        return skill.content
