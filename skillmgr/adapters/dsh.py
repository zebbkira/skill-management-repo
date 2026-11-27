"""DeepSeek Harness Agent 适配器"""

from skillmgr.adapters.base import AgentAdapter
from skillmgr.models import Skill


class DshAdapter(AgentAdapter):
    """DeepSeek Harness（dsh）适配器。

    skill 目录结构与 Claude Code 相同：~/.dsh/skills/<skill_name>/SKILL.md，
    SKILL.md 使用 YAML frontmatter（name / description）+ markdown 正文。
    """

    agent_name = "dsh"
    default_skill_path = "~/.dsh/skills"
    skill_file_ext = ".md"

    def transform_content(self, skill: Skill) -> str:
        """DeepSeek Harness 直接使用原始 markdown 内容（含 frontmatter）"""
        return skill.content
