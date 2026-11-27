"""数据模型定义"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Skill 相关
# ---------------------------------------------------------------------------

class SkillSource(BaseModel):
    """Skill 的可选上游更新源配置（写入 skill.yaml 的 source 字段）"""

    type: str = "git"  # git / clawhub / skillhub / manual
    url: str = ""  # Git 仓库 URL（如 https://github.com/anthropics/skills）
    ref: str = "main"  # Git 分支或 tag
    subdir: str = ""  # monorepo 中的相对子目录（如 skills/docx）
    commit: str = ""  # 上次同步的上游 commit SHA
    slug: str = ""  # clawhub / skillhub 的 slug
    version: str = ""  # clawhub / skillhub 版本号
    exclude: list[str] = Field(default_factory=list)  # 拉取上游时剔除的非 skill 路径模式
    note: str = ""  # 可选说明

    def compact_dump(self) -> dict:
        """只导出非空字段，保持 skill.yaml 整洁可读。"""
        raw = self.model_dump()
        out: dict = {"type": raw["type"]}
        for key in ("url", "ref", "subdir", "commit", "slug", "version", "exclude", "note"):
            val = raw.get(key)
            if val:
                out[key] = val
        return out


class SkillMeta(BaseModel):
    """skill.yaml 中的元数据"""

    name: str
    description: str = ""
    version: str = "1.0.0"
    category: str = ""
    tags: list[str] = Field(default_factory=list)
    preserve: list[str] = Field(default_factory=list)
    source: Optional[SkillSource] = None
    created: str = Field(default_factory=lambda: date.today().isoformat())
    updated: str = Field(default_factory=lambda: date.today().isoformat())


class Skill(BaseModel):
    """完整的 Skill 对象（元数据 + 内容）"""

    meta: SkillMeta
    content: str = ""  # skill.md 的文本内容
    source_dir: str = ""  # skill 源目录绝对路径，用于复制附加文件

    @property
    def name(self) -> str:
        return self.meta.name


# ---------------------------------------------------------------------------
# Agent 相关
# ---------------------------------------------------------------------------

class AgentConfig(BaseModel):
    """单个 Agent 在本设备上的配置"""

    enabled: bool = False
    skill_path: str = ""

    def resolved_path(self) -> Path:
        return Path(self.skill_path).expanduser().resolve()


# ---------------------------------------------------------------------------
# 设备相关
# ---------------------------------------------------------------------------

class DeviceConfig(BaseModel):
    """本设备的基本信息"""

    id: str = ""
    name: str = ""
    type: str = "terminal"  # terminal / server


class RepoConfig(BaseModel):
    """Git 中心仓库配置"""

    url: str = ""
    branch: str = "main"


class AppConfig(BaseModel):
    """完整的应用配置（对应 config.yaml）"""

    device: DeviceConfig = Field(default_factory=DeviceConfig)
    repo: RepoConfig = Field(default_factory=RepoConfig)
    agents: dict[str, AgentConfig] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# 设备注册表（存储在 registry/devices/{device_id}.yaml）
# ---------------------------------------------------------------------------

class AgentStatus(BaseModel):
    """某设备上某 Agent 的 skill 安装状态"""

    enabled: bool = False
    installed_skills: list[str] = Field(default_factory=list)


class DeviceReport(BaseModel):
    """设备注册报告"""

    device_id: str
    device_name: str = ""
    device_type: str = "terminal"
    agents: dict[str, AgentStatus] = Field(default_factory=dict)
    last_report: str = Field(default_factory=lambda: date.today().isoformat())


# ---------------------------------------------------------------------------
# 同步状态
# ---------------------------------------------------------------------------

class SkillSyncStatus(BaseModel):
    """单个 skill 在某 agent 上的同步状态"""

    skill_name: str
    agent_name: str
    status: str = "unknown"  # installed / outdated / modified / conflict / unadopted / ignored / missing
    local_version: Optional[str] = None
    repo_version: Optional[str] = None
    baseline_commit: Optional[str] = None
    adopted_from: Optional[str] = None
