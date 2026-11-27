"""Google Antigravity Agent 适配器"""

from skillmgr.adapters.base import AgentAdapter
from skillmgr.models import Skill


class AntigravityAdapter(AgentAdapter):
    """Google Antigravity 适配器。

    全局 skill 目录为 ~/.gemini/config/skills/<skill_name>/SKILL.md，App / CLI / IDE 共用。
    注意不是旧版 IDE 的 ~/.gemini/antigravity/skills/（Antigravity App 不读该目录）。
    SKILL.md 使用 YAML frontmatter（name / description）+ markdown 正文。
    """

    agent_name = "antigravity"
    default_skill_path = "~/.gemini/config/skills"
    skill_file_ext = ".md"

    def transform_content(self, skill: Skill) -> str:
        """Antigravity 直接使用原始 markdown 内容（含 frontmatter）"""
        return skill.content
