"""配置管理模块"""

from __future__ import annotations

import uuid
from pathlib import Path

import yaml

from skillmgr.models import AgentConfig, AppConfig, DeviceConfig, RepoConfig

# 项目根目录（skillmgr 所在仓库的根）
ROOT_DIR = Path(__file__).resolve().parent.parent

CONFIG_FILE = ROOT_DIR / "config.yaml"
SKILLS_DIR = ROOT_DIR / "skills"
REGISTRY_DIR = ROOT_DIR / "registry" / "devices"


def _default_agents() -> dict[str, AgentConfig]:
    """返回所有支持的 Agent 默认配置"""
    return {
        "qoder": AgentConfig(enabled=False, skill_path="~/.qoder/skills"),
        "qoder-cn": AgentConfig(enabled=False, skill_path="~/.qoder-cn/skills"),
        "claude": AgentConfig(enabled=False, skill_path="~/.claude/skills"),
        "openclaw": AgentConfig(enabled=False, skill_path="~/.openclaw/skills"),
        "qwenpaw": AgentConfig(enabled=False, skill_path="~/.qwenpaw/skills"),
        "hermes": AgentConfig(enabled=False, skill_path="~/.hermes/skills"),
        "trae": AgentConfig(enabled=False, skill_path="~/.trae/skills"),
        "trae-cn": AgentConfig(enabled=False, skill_path="~/.trae-cn/skills"),
        "codex": AgentConfig(enabled=False, skill_path="~/.codex/skills"),
        "obsidian": AgentConfig(enabled=False, skill_path="~/.obsidian/skills"),
        "zcode": AgentConfig(enabled=False, skill_path="~/.zcode/skills"),
        "workbuddy": AgentConfig(enabled=False, skill_path="~/.workbuddy/skills"),
        "mimocode": AgentConfig(enabled=False, skill_path="~/.config/mimocode/skills"),
        "dsh": AgentConfig(enabled=False, skill_path="~/.dsh/skills"),
        "antigravity": AgentConfig(enabled=False, skill_path="~/.gemini/config/skills"),
    }


def generate_device_id() -> str:
    """生成一个简短的设备 ID"""
    return f"device-{uuid.uuid4().hex[:8]}"


def default_config() -> AppConfig:
    """生成默认配置"""
    return AppConfig(
        device=DeviceConfig(id=generate_device_id(), name="", type="terminal"),
        repo=RepoConfig(url="", branch="main"),
        agents=_default_agents(),
    )


def load_config(path: Path | None = None) -> AppConfig:
    """加载配置文件，不存在则返回默认配置"""
    path = path or CONFIG_FILE
    if not path.exists():
        return default_config()
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    # 将 agents 中的 dict 转为 AgentConfig
    agents_raw = raw.get("agents", {})
    agents = {}
    for name, conf in agents_raw.items():
        if isinstance(conf, dict):
            agents[name] = AgentConfig(**conf)
        else:
            agents[name] = AgentConfig()
    return AppConfig(
        device=DeviceConfig(**raw.get("device", {})),
        repo=RepoConfig(**raw.get("repo", {})),
        agents=agents,
    )


def save_config(config: AppConfig, path: Path | None = None) -> None:
    """保存配置到文件"""
    path = path or CONFIG_FILE
    data = {
        "device": config.device.model_dump(),
        "repo": config.repo.model_dump(),
        "agents": {
            name: agent.model_dump() for name, agent in config.agents.items()
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(data, f, default_flow_style=False, allow_unicode=True, sort_keys=False)


def get_enabled_agents(config: AppConfig) -> dict[str, AgentConfig]:
    """获取所有已启用的 Agent"""
    return {name: agent for name, agent in config.agents.items() if agent.enabled}
