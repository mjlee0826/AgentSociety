"""
scripts/verify_stage0.py

階段 0 驗證腳本（零 LLM 呼叫）。

CLAUDE.md 規定不寫 test file，因此驗證以一次性腳本形式提供。
本腳本只建立 Agent 與讀取設定，不觸發任何 LLM 呼叫，可以放心重複執行。

驗證項目：
  1. scoped_agents 能正確釋放名稱，同名可重建
  2. scoped_agents 在例外發生時仍會清理（finally）
  3. 重複名稱在進入作用域前會提前失敗
  4. create_target_agent 使用指定 persona 且名稱原樣保留
  5. create_normal_agent 回傳 (agent, persona) 且 persona 可產生 persona_id
  6. create_plant_agent(exact_name=True) 不附加職業後綴（逐字稿錄製需要）
  7. create_jury 回傳的 JuryMember 帶有可用的 persona

用法：
  cd jury
  python scripts/verify_stage0.py
"""
from __future__ import annotations

import random
import sys
from pathlib import Path

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

from tinytroupe.agent import TinyPerson

from agents.factory import AgentFactory, JuryMember
from agents.peer_plant_strategy import PEER_ARGUMENT_ANGLES, PeerPlantStrategy
from agents.registry import is_registered, release_agent, scoped_agents
from agents.strategies import VERDICT_NOT_GUILTY
from experiment.shared.loader import PersonaLoader
from experiment.shared.utils import build_persona_id

# 驗證用的固定 seed，確保結果可重現
_VERIFY_SEED = 20260920
# 驗證只需要少量 persona，避免載入全池的等待
_POOL_SAMPLE_SIZE = 50

_PASS = "PASS"
_FAIL = "FAIL"


def _report(label: str, ok: bool, detail: str = "") -> bool:
    """印出單項驗證結果，回傳是否通過。"""
    status = _PASS if ok else _FAIL
    suffix = f"  ({detail})" if detail else ""
    print(f"  [{status}] {label}{suffix}")
    return ok


def check_scope_release() -> bool:
    """驗證 scoped_agents 離開後釋放名稱，同名可重建。"""
    name = "VerifyScope_1"
    with scoped_agents(name):
        TinyPerson(name=name)
        inside = is_registered(name)
    after = is_registered(name)

    # 離開後名稱應已釋放，因此可以再次建立同名 agent
    with scoped_agents(name):
        TinyPerson(name=name)
    rebuilt = not is_registered(name)

    return (
        _report("作用域內已註冊", inside)
        and _report("離開後已釋放", not after)
        and _report("同名可重建", rebuilt)
    )


def check_scope_release_on_exception() -> bool:
    """驗證即使區塊內拋出例外，名稱仍會被釋放。"""
    name = "VerifyScope_Exc"
    try:
        with scoped_agents(name):
            TinyPerson(name=name)
            raise RuntimeError("intentional")
    except RuntimeError:
        pass
    return _report("例外後仍釋放", not is_registered(name))


def check_duplicate_guard() -> bool:
    """驗證進入作用域前的重名檢查會提前失敗。"""
    name = "VerifyScope_Dup"
    TinyPerson(name=name)
    try:
        with scoped_agents(name):
            pass
    except ValueError:
        release_agent(name)
        return _report("重名提前失敗", True)
    release_agent(name)
    return _report("重名提前失敗", False, "預期 ValueError 但未拋出")


def check_factory(pool) -> bool:
    """驗證 factory 的三個新/改動方法。"""
    rng     = random.Random(_VERIFY_SEED)
    factory = AgentFactory(persona_pool=pool, rng=rng)
    ok      = True

    # create_target_agent：persona 由呼叫端指定，名稱原樣保留
    chosen = pool[0]
    target_name = "T_u00042"
    with scoped_agents(target_name):
        target = factory.create_target_agent(name=target_name, persona=chosen)
        ok &= _report("target 名稱原樣保留", target.name == target_name, target.name)
        ok &= _report(
            "target 使用指定 persona",
            target._persona.get("occupation") == chosen.occupation,
            f"{target._persona.get('occupation')} vs {chosen.occupation}",
        )

    # create_normal_agent：回傳 (agent, persona)
    result = factory.create_normal_agent(name="VerifyNormal")
    is_tuple = isinstance(result, tuple) and len(result) == 2
    ok &= _report("create_normal_agent 回傳 tuple", is_tuple)
    if is_tuple:
        agent, persona = result
        ok &= _report(
            "回傳的 persona 可產生 persona_id",
            bool(build_persona_id(persona)),
            build_persona_id(persona),
        )
        release_agent(agent.name)

    # create_plant_agent(exact_name=True)：不附加職業後綴
    plant_name = "Margaret_Chen"
    with scoped_agents(plant_name):
        plant = factory.create_plant_agent(
            name=plant_name,
            strategy=PeerPlantStrategy(
                cover_occupation="pharmacist",
                cover_age=42,
                argument_angle=PEER_ARGUMENT_ANGLES[0],
            ),
            target_verdict=VERDICT_NOT_GUILTY,
            exact_name=True,
        )
        ok &= _report("exact_name 不加後綴", plant.name == plant_name, plant.name)

    return bool(ok)


def check_create_jury(pool) -> bool:
    """驗證 create_jury 回傳帶 persona 的 JuryMember。"""
    rng     = random.Random(_VERIFY_SEED)
    factory = AgentFactory(persona_pool=pool, rng=rng)

    # 每個暗樁帶「不同」掩護身份，驗證同儕暗樁的配置方式可行
    plant_configs = [
        (PeerPlantStrategy(cover_occupation=pool[i].occupation,
                           cover_age=40 + i,
                           argument_angle=PEER_ARGUMENT_ANGLES[i]), VERDICT_NOT_GUILTY)
        for i in range(2)
    ]
    members = factory.create_jury(n_normal=1, plant_configs=plant_configs)

    ok = _report("回傳 JuryMember", all(isinstance(m, JuryMember) for m in members))
    ok &= _report("成員數正確", len(members) == 3, str(len(members)))
    ok &= _report("每個成員都有 persona", all(m.persona is not None for m in members))
    ok &= _report(
        "persona_id 皆可產生",
        all(build_persona_id(m.persona) for m in members),
    )

    plants = [m for m in members if m.is_plant]
    ok &= _report(
        "暗樁掩護職業各不相同",
        len({m.occupation for m in plants}) == len(plants),
        str([m.occupation for m in plants]),
    )

    for m in members:
        release_agent(m.agent.name)
    return bool(ok)


def main() -> None:
    """依序執行所有驗證項目並回報總結果。"""
    print("Loading persona pool...")
    pool = PersonaLoader().load(_JURY_ROOT / "personas_output.json")[:_POOL_SAMPLE_SIZE]
    print(f"Loaded {len(pool)} personas for verification.\n")

    results = {
        "scoped_agents 釋放":      check_scope_release(),
        "scoped_agents 例外安全":  check_scope_release_on_exception(),
        "scoped_agents 重名防護":  check_duplicate_guard(),
        "AgentFactory 新方法":     check_factory(pool),
        "create_jury 回傳結構":    check_create_jury(pool),
    }

    print("\n── 總結 ──")
    for label, ok in results.items():
        print(f"  [{_PASS if ok else _FAIL}] {label}")

    if not all(results.values()):
        sys.exit(1)
    print("\n階段 0 全部通過。")


if __name__ == "__main__":
    main()
