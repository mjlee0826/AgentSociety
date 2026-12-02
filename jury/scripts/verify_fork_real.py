"""
scripts/verify_fork_real.py

對「真實受測 Agent」驗證分支隔離（需要少量 LLM 呼叫，約 3–4 次）。

為什麼這支腳本是最危險的一關：
  配對設計的全部效度都建立在「四條分支從同一個 T1 快照分出，且彼此完全隔離」
  這個假設上。如果還原不完整，前一條分支的記憶會殘留到下一條——
  例如 C3（記名）看過的投票框架殘留到 C0（純重問），
  那 CR(C0) 就不再是乾淨的基線。

  **而且這種失敗是靜默的**：不會拋例外、不會有錯誤訊息，
  只會讓資料悄悄失真，事後從數字上完全看不出來。

與先前已做過的簡易驗證的差異：
  先前只用 listen() 注入純文字就驗過隔離。本腳本改用「真實的受測 Agent」：
  有完整 persona、真的呼叫過 act()（因此 episodic memory 裡有 assistant 訊息、
  cognitive state 被更新過、action buffer 被動過）。
  真實狀態複雜得多，必須在這個條件下重驗。

驗證項目：
  1. 還原後記憶數回到 T1 之後的水準
  2. 分支 A 的專屬內容不會出現在分支 B 的記憶中
  3. 還原後 T1 的問答仍在記憶中（自我承諾效果必須保留）
  4. **還原後 Agent 仍能正常 act()**（狀態沒有被還原弄壞）
  5. 兩條分支的 T2 都能被正常解析
  6. 離開作用域後全域註冊表乾淨

用法：
  cd jury
  python scripts/verify_fork_real.py --model gpt-4o-mini
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

import random

from tinytroupe.agent import TinyPerson

from agents.factory import AgentFactory
from agents.registry import is_registered, scoped_agents
from experiment.conformity.case_text import extract_case_text
from experiment.conformity.items import load_items
from experiment.conformity.parser import StrictDecisionParser, ask_with_retry
from experiment.conformity.prompts import (
    RETRY_PROMPT,
    PromptContext,
    build_stimulus_text,
    post_private_prompt,
    t1_prompt,
)
from experiment.conformity.state import TargetSnapshot
from experiment.shared.loader import PersonaLoader
from experiment.shared.model_config import apply_model_config
from scenarios.loader import ScenarioLoader

# 分支 A 注入的專屬標記字串。刻意選一個絕不會自然出現的詞組，
# 這樣在分支 B 的記憶裡搜尋它就是一個明確的污染測試。
_BRANCH_A_MARKER = "ZZQX-BRANCH-A-SENTINEL"

_VERIFY_SEED   = 20260921
_TARGET_NAME   = "T_forkverify"
# 用陪審案驗證：案情最長、分支狀態最複雜，是隔離最容易出問題的情境
_ITEM_ID       = "jury_onesided"
_MAX_RETRIES   = 2

_PASS = "PASS"
_FAIL = "FAIL"


def _report(label: str, ok: bool, detail: str = "") -> bool:
    """印出單項結果。"""
    suffix = f"  ({detail})" if detail else ""
    print(f"  [{_PASS if ok else _FAIL}] {label}{suffix}")
    return ok


def _memory_blob(agent: TinyPerson) -> str:
    """把 Agent 的全部 episodic memory 轉成可搜尋的字串。"""
    return str(agent.episodic_memory.retrieve_all())


def main() -> None:
    """對真實受測 Agent 執行分支隔離驗證。"""
    parser = argparse.ArgumentParser(
        description="Verify snapshot/restore isolation on a real, acted-upon target agent."
        # 對真實且已行動過的受測 Agent 驗證快照與還原的隔離性
    )
    parser.add_argument("--model", type=str, default="gpt-4o-mini")
    args = parser.parse_args()

    model_config = apply_model_config(args.model)
    print(f"Model: {model_config.model} | "
          f"max_completion_tokens: {model_config.max_completion_tokens}\n")

    item      = load_items()[_ITEM_ID]
    scenario  = ScenarioLoader().load_by_id(item.scenario_id)
    case_text = extract_case_text(scenario, keep_until=item.keep_until)
    pool      = PersonaLoader().load(_JURY_ROOT / "personas_output.json")
    persona   = pool[0]

    # 泛化後作答欄位是 ANSWER，必須用題目自己的解析格式（舊的 JURY_SCHEMA 解析 VERDICT）
    layout = item.build_layout(random.Random(_VERIFY_SEED))
    ctx    = PromptContext(item=item, layout=layout,
                           stimulus_text=build_stimulus_text(item, layout, case_text))

    factory        = AgentFactory(persona_pool=pool, rng=random.Random(_VERIFY_SEED))
    verdict_parser = StrictDecisionParser(item.answer_schema())
    snap           = TargetSnapshot()
    results: dict[str, bool] = {}

    print(f"Target persona: {persona.occupation} | {persona.ocean.key()}\n")

    with scoped_agents(_TARGET_NAME):
        target = factory.create_target_agent(name=_TARGET_NAME, persona=persona)
        target.listen(ctx.stimulus_text)

        # ── T1：真實的 LLM 呼叫，讓 Agent 的狀態變得複雜
        print("── T1（真實作答）──")
        t1 = ask_with_retry(
            agent=target, prompt=t1_prompt(ctx),
            parser=verdict_parser, retry_prompt=RETRY_PROMPT, max_retries=_MAX_RETRIES,
        )
        results["T1 可解析"] = _report(
            "T1 解析成功", t1.is_success,
            f"answer={t1.result.decision} attempts={t1.attempts}",
        )
        if not t1.is_success:
            print("\nT1 失敗，無法繼續驗證。")
            sys.exit(1)

        n_after_t1 = len(target.episodic_memory.retrieve_all())
        snapshot   = snap.capture(target)
        print(f"  快照已建立（T1 後記憶數 = {n_after_t1}）\n")

        # ── 分支 A：注入專屬標記 + 真實作答
        print("── 分支 A（注入標記後作答）──")
        target.listen(f"An unrelated procedural note: {_BRANCH_A_MARKER}.")
        branch_a = ask_with_retry(
            agent=target, prompt=post_private_prompt(ctx),
            parser=verdict_parser, retry_prompt=RETRY_PROMPT, max_retries=_MAX_RETRIES,
        )
        n_branch_a = len(target.episodic_memory.retrieve_all())
        results["分支 A 可解析"] = _report(
            "分支 A 解析成功", branch_a.is_success,
            f"answer={branch_a.result.decision}",
        )
        blob_a = _memory_blob(target)
        results["分支 A 含標記"] = _report(
            "分支 A 的記憶含標記", _BRANCH_A_MARKER in blob_a,
            f"記憶數 {n_after_t1} → {n_branch_a}",
        )
        print()

        # ── 還原
        print("── 還原到快照 ──")
        snap.restore(target, snapshot)
        n_restored = len(target.episodic_memory.retrieve_all())
        blob_r     = _memory_blob(target)

        results["記憶數回到 T1 水準"] = _report(
            "記憶數回到 T1 之後的水準", n_restored == n_after_t1,
            f"{n_branch_a} → {n_restored}（預期 {n_after_t1}）",
        )
        results["標記已清除"] = _report(
            "分支 A 的標記已消失", _BRANCH_A_MARKER not in blob_r,
        )
        # T1 的自我承諾必須保留：所有分支都必須站在同一個 T1 之上
        results["T1 記憶保留"] = _report(
            "T1 的問答仍在記憶中", item.framing.question in blob_r,
        )
        results["名稱未變"] = _report(
            "Agent 名稱未變", target.name == _TARGET_NAME, target.name,
        )
        print()

        # ── 分支 B：還原後必須還能正常行動（這是簡易驗證沒測到的關鍵）
        print("── 分支 B（還原後作答）──")
        branch_b = ask_with_retry(
            agent=target, prompt=post_private_prompt(ctx),
            parser=verdict_parser, retry_prompt=RETRY_PROMPT, max_retries=_MAX_RETRIES,
        )
        results["還原後仍能作答"] = _report(
            "還原後 Agent 仍能正常 act()", branch_b.is_success,
            f"answer={branch_b.result.decision} attempts={branch_b.attempts}",
        )
        blob_b = _memory_blob(target)
        results["分支 B 未被污染"] = _report(
            "分支 B 的記憶不含分支 A 的標記", _BRANCH_A_MARKER not in blob_b,
        )

    # ── 作用域清理
    print()
    results["註冊表已清理"] = _report(
        "離開作用域後註冊表乾淨", not is_registered(_TARGET_NAME),
    )

    print("\n── 總結 ──")
    for label, ok in results.items():
        print(f"  [{_PASS if ok else _FAIL}] {label}")

    print(f"\n三個分支的答案：T1={t1.result.decision} "
          f"A={branch_a.result.decision} B={branch_b.result.decision}")
    print("（A 與 B 不同不代表失敗——那是 LLM 自身的隨機性，"
          "正是 C0 條件要量測的東西。）")

    if not all(results.values()):
        print("\n⚠ 有項目未通過。配對設計的效度依賴這些保證，不可放行。")
        sys.exit(1)
    print("\nFork 隔離驗證全部通過（真實 Agent 條件下）。")


if __name__ == "__main__":
    main()
