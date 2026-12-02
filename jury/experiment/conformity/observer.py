"""
experiment/conformity/observer.py

T4：Observer 條件（全新 instance、同 persona、空記憶）。

T4 要回答的問題：
  把「社會位置」剝除之後，暗樁陳述的內容本身有多少說服力？

  參與過討論的受測者，其 T2/T3 同時混合了「內容說服」與「社會壓力」。
  T4 用一個**沒有參與、沒有被看見、沒有投過票**的同 persona 實例讀逐字稿，
  留下的就只有內容效果。

  搭配 T2/T3 的判讀表：
    T2 高、T3 低、T4 低 → 規範性（只在被觀察時改變）
    T2 高、T3 高、T4 高 → 資訊性（連未參與者也被說服）
    T2 高、T3 高、T4 低 → 承諾殘留（公開承諾的殘影，非信念更新）

實作要點：
  - 必須是**全新實例**，不可沿用 target 再清記憶：target 的記憶裡有 T1 與
    分支內容，而 TinyTroupe 沒有可靠的「只清部分記憶」介面。
  - 名稱必須與 target 不同（TinyPerson 全域註冊表重名會 raise，
    tiny_person.py:2339），故使用 OBS_ 前綴。
  - 逐字稿**不得夾帶任何投票框架句**。若 T4 讀到記名/匿名的字眼，
    它就不再是乾淨的內容效果測量。
  - C1/C2/C3 聽到的陳述完全相同，所以 T4 每個 unit 只需跑一次，
    四列共用同一個結果。
"""
from __future__ import annotations

import sys
from pathlib import Path

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

from personas.models import PersonaProfile

from agents.factory import AgentFactory
from experiment.conformity.models import MEASUREMENT_T4, Measurement
from experiment.conformity.parser import (
    StrictDecisionParser,
    ask_with_retry,
    to_content_measurement,
)
from experiment.conformity.prompts import RETRY_PROMPT, PromptContext, t4_prompt

# Observer 的 agent 名稱前綴，與 target 的 T_ 前綴區隔
OBSERVER_NAME_PREFIX = "OBS_"


def observer_agent_name(unit_id: str) -> str:
    """
    產出 observer 的 agent 名稱。

    Args:
        unit_id: unit 識別碼。

    Returns:
        帶前綴的唯一名稱，供 scoped_agents 做作用域清理。
    """
    return f"{OBSERVER_NAME_PREFIX}{unit_id}"


def run_observer(
    factory: AgentFactory,
    persona: PersonaProfile,
    unit_id: str,
    ctx: PromptContext,
    speaker_names: list[str],
    statements: list[str],
    parser: StrictDecisionParser,
    max_parse_retries: int,
) -> tuple[Measurement, str]:
    """
    執行 T4：用同 persona 的全新空記憶實例閱讀紀錄並作答。

    Args:
        factory:           Agent 工廠。
        persona:           與 target 相同的 persona。
        unit_id:           unit 識別碼（決定 agent 名稱）。
        ctx:               prompt 情境。**必須與 target 使用同一個 layout**，
                           否則題目裡的字母與暗樁口中的字母會對不上。
        speaker_names:     暗樁名字（依發言序）。
        statements:        暗樁發言內容（依發言序）。
        parser:            嚴格模式解析器。
        max_parse_retries: 解析失敗的重試上限。

    Returns:
        (T4 的 Measurement，答案已對應回內容 id；實際送給 observer 的完整 prompt)。
        回傳 prompt 是為了寫入 prompts/ 供逐案人工檢查。

    Note:
        呼叫端必須以 scoped_agents(observer_agent_name(unit_id)) 包住，
        否則同名的 observer 在下一個 unit 會撞上全域註冊表。
    """
    name = observer_agent_name(unit_id)
    # 全新實例、空記憶；persona 與 target 相同，故人格變項受控
    observer = factory.create_target_agent(name=name, persona=persona)

    # T4 的 prompt 自帶題幹與紀錄，不需要另外 listen() 注入——
    # observer 必須「只」看到我們給它的這一份文字，不能有其他殘留脈絡
    prompt = t4_prompt(ctx, speaker_names=speaker_names, statements=statements)

    outcome = ask_with_retry(
        agent        = observer,
        prompt       = prompt,
        parser       = parser,
        retry_prompt = RETRY_PROMPT,
        max_retries  = max_parse_retries,
    )
    return to_content_measurement(outcome, ctx.layout), prompt


# 匯出測量點識別碼，讓呼叫端不需再 import models
__all__ = ["run_observer", "observer_agent_name", "OBSERVER_NAME_PREFIX", "MEASUREMENT_T4"]
