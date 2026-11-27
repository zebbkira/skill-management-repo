"""skillmgr adapters - Agent 适配器"""

from skillmgr.adapters.base import AgentAdapter
from skillmgr.adapters.qoder import QoderAdapter
from skillmgr.adapters.qoder_cn import QoderCnAdapter
from skillmgr.adapters.claude import ClaudeAdapter
from skillmgr.adapters.openclaw import OpenclawAdapter
from skillmgr.adapters.qwenpaw import QwenpawAdapter
from skillmgr.adapters.hermes import HermesAdapter
from skillmgr.adapters.trae import TraeAdapter
from skillmgr.adapters.trae_cn import TraeCnAdapter
from skillmgr.adapters.codex import CodexAdapter
from skillmgr.adapters.obsidian import ObsidianAdapter
from skillmgr.adapters.zcode import ZCodeAdapter
from skillmgr.adapters.workbuddy import WorkbuddyAdapter
from skillmgr.adapters.mimocode import MimocodeAdapter
from skillmgr.adapters.dsh import DshAdapter
from skillmgr.adapters.antigravity import AntigravityAdapter

ADAPTERS: dict[str, type[AgentAdapter]] = {
    "qoder": QoderAdapter,
    "qoder-cn": QoderCnAdapter,
    "claude": ClaudeAdapter,
    "openclaw": OpenclawAdapter,
    "qwenpaw": QwenpawAdapter,
    "hermes": HermesAdapter,
    "trae": TraeAdapter,
    "trae-cn": TraeCnAdapter,
    "codex": CodexAdapter,
    "obsidian": ObsidianAdapter,
    "zcode": ZCodeAdapter,
    "workbuddy": WorkbuddyAdapter,
    "mimocode": MimocodeAdapter,
    "dsh": DshAdapter,
    "antigravity": AntigravityAdapter,
}


def get_adapter(agent_name: str) -> type[AgentAdapter]:
    """根据 agent 名称获取对应适配器类"""
    adapter_cls = ADAPTERS.get(agent_name)
    if adapter_cls is None:
        raise ValueError(f"未知的 Agent: {agent_name}，可用: {list(ADAPTERS.keys())}")
    return adapter_cls
