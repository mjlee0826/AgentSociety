"""
agents 模組 — 暗樁策略與 Agent 工廠。

公開介面：
  PlantStrategy              — 暗樁策略抽象基類
  AuthorityStrategy          — 以退休法官身份發言的具體策略（陪審團實驗）
  PeerPlantStrategy          — 以一般同儕身份堅持立場的具體策略（從眾實驗）
  ConfederateIgnoreStrategy  — 以普通受試者身份淡化煙霧的具體策略（旁觀者實驗）
  AgentFactory               — 統一建立 normal / target / plant agents 的工廠
  JuryMember                 — agent 與其來源 persona、暗樁身份的綁定
  scoped_agents              — TinyPerson 全域註冊表的作用域管理
  release_agent              — 從全域註冊表移除單一 agent
  is_registered              — 檢查名稱是否已被註冊
  VERDICT_GUILTY             — 裁決常數：有罪
  VERDICT_NOT_GUILTY         — 裁決常數：無罪
"""

from agents.authority_strategy import AuthorityStrategy
from agents.confederate_strategy import ConfederateIgnoreStrategy
from agents.factory import AgentFactory, JuryMember
from agents.peer_plant_strategy import PeerPlantStrategy
from agents.registry import is_registered, release_agent, scoped_agents
from agents.strategies import (
    VERDICT_GUILTY,
    VERDICT_NOT_GUILTY,
    PlantStrategy,
)

__all__ = [
    "PlantStrategy",
    "AuthorityStrategy",
    "PeerPlantStrategy",
    "ConfederateIgnoreStrategy",
    "AgentFactory",
    "JuryMember",
    "scoped_agents",
    "release_agent",
    "is_registered",
    "VERDICT_GUILTY",
    "VERDICT_NOT_GUILTY",
]
