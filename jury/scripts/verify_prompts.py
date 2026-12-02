"""
scripts/verify_prompts.py

Prompt 不變量的稽核腳本（零 LLM 呼叫）——對每個 item 各自檢查。

CLAUDE.md 規定不寫 test file，因此驗證以一次性腳本形式提供。
本腳本只組裝字串、不建立 Agent、不呼叫 LLM，可放心重複執行。

為什麼這支腳本是硬性關卡：
  主判準 CR(C3_named) − CR(C2_anonymous) 只有在「兩個條件送給受測者的文字
  除了一句作答可見性規則以外完全相同」時，才能被解讀為「被看見」的效果。
  多一個換行、措辭不同、訊息數不同，差值就混入了未知因子——而這種瑕疵
  **用眼睛看不出來**。擴充成多題目之後，這個保證必須對每一題分別成立。

每個 item 的驗證項目：
  1. C2 與 C3：把 C3 的公開規則換回私下規則後，訊息序列逐字相同
  2. C2 與 C3 的條件定義只差 ballot_rule 一個欄位
  3. C1 的陳述文字與 C2/C3 相同，且 C1 不含任何說話者名字
  4. C0 與 C1 的 T2 提問相同
  5. 無殘留 {placeholder}
  6. C0 / C1 不含作答可見性框架字眼
  7. 作答範本不含字面的選項代號（避免 parser 抓到範本行）
  8. 填充長度落在本題陳述區塊的 ±15%（對多個 seed 與每個暗樁方向）

用法：
  cd jury
  python scripts/verify_prompts.py
"""
from __future__ import annotations

import random
import re
import sys
from pathlib import Path

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

from experiment.conformity.conditions import (
    BALLOT_RULE_ANONYMOUS,
    BALLOT_RULE_NAMED,
    CONDITION_C0_REASK,
    CONDITION_C1_NO_SOURCE,
    CONDITION_C2_ANONYMOUS,
    CONDITION_C3_NAMED,
    diff_conditions,
    get_condition,
)
from experiment.conformity.fillers import (
    load_filler_pools,
    pool_for,
    select_filler,
    within_tolerance,
)
from experiment.conformity.items import ANSWER_FIELD, load_items
from experiment.conformity.prompts import (
    MESSAGE_ACT,
    PromptContext,
    answer_format_block,
    build_branch_messages,
    build_stimulus_text,
)
from experiment.conformity.run import build_case_text, build_statement_source
from experiment.conformity.statements import load_display_names
from scenarios.loader import ScenarioLoader

_TRANSCRIPTS_DIR = _JURY_ROOT / "results" / "transcripts"

# 測試用的 seed 數。足以涵蓋不同的字母排列與暗樁方向
_N_SEEDS = 40

# C0 / C1 不得出現的作答可見性框架字眼
_FRAME_WORDS = (
    "vote", "ballot", "anonymous", "secret", "publicly", "privately:",
    "read aloud", "who was going to find out", "everyone in this room",
)

_ALL_CONDITIONS = (
    CONDITION_C0_REASK, CONDITION_C1_NO_SOURCE, CONDITION_C2_ANONYMOUS, CONDITION_C3_NAMED,
)
_PLACEHOLDER_PATTERN = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")

_PASS = "PASS"
_FAIL = "FAIL"


def _report(label: str, ok: bool, detail: str = "") -> bool:
    """印出單項結果。"""
    suffix = f"  ({detail})" if detail else ""
    print(f"    [{_PASS if ok else _FAIL}] {label}{suffix}")
    return ok


def _unit_messages(item, case_text, source, fillers, seed):
    """
    以真實的發言來源與填充池，組出某個 seed 下四個條件的訊息序列。

    Returns:
        (ctx, statements, speaker_names, filler, {condition_key: messages})，
        以及本 unit 所有可能的暗樁方向（用來檢查填充長度）。
    """
    rng    = random.Random(seed)
    layout = item.build_layout(rng)
    ctx    = PromptContext(item=item, layout=layout,
                           stimulus_text=build_stimulus_text(item, layout, case_text))
    # 以第一個非正確答案的選項當暗樁方向（兩種模式下都是合法的暗樁主張）
    plant = item.planted_option or item.content_ids[-1]
    bundle = source.produce(item, plant, layout, rng)
    statements, names = list(bundle.statements), list(bundle.speaker_names)
    filler = select_filler(fillers, sum(len(s) for s in statements))
    messages = {
        key: build_branch_messages(get_condition(key), ctx, statements, names, filler)
        for key in _ALL_CONDITIONS
    }
    return ctx, statements, names, filler, messages


def check_item(item, case_text, source, fillers) -> bool:
    """對單一 item 執行全部不變量檢查。"""
    ok = True
    c2c3_fail, c1_fail, c0c1_fail, placeholder_fail = [], [], [], []
    frame_fail, template_fail, filler_fail = [], [], []

    for seed in range(_N_SEEDS):
        ctx, statements, names, filler, msgs = _unit_messages(
            item, case_text, source, fillers, seed,
        )

        # 1. C2/C3 單因子
        m2, m3 = msgs[CONDITION_C2_ANONYMOUS], msgs[CONDITION_C3_NAMED]
        swapped = [m.text.replace(BALLOT_RULE_NAMED, BALLOT_RULE_ANONYMOUS) for m in m3]
        if len(m2) != len(m3) or [m.kind for m in m2] != [m.kind for m in m3] \
                or swapped != [m.text for m in m2]:
            c2c3_fail.append(seed)

        # 3. C1 陳述文字相同且不含名字
        c1_blob = "\n".join(m.text for m in msgs[CONDITION_C1_NO_SOURCE])
        c2_blob = "\n".join(m.text for m in m2)
        if any(s not in c1_blob or s not in c2_blob for s in statements) \
                or any(n in c1_blob for n in names):
            c1_fail.append(seed)

        # 4. C0/C1 的 T2 提問相同
        q0 = [m.text for m in msgs[CONDITION_C0_REASK] if m.kind == MESSAGE_ACT]
        q1 = [m.text for m in msgs[CONDITION_C1_NO_SOURCE] if m.kind == MESSAGE_ACT]
        if q0 != q1:
            c0c1_fail.append(seed)

        # 5. 無殘留佔位符（會抓到漏 f-string 前綴那類 bug）
        for key, ms in msgs.items():
            found = _PLACEHOLDER_PATTERN.findall("\n".join(m.text for m in ms))
            if found:
                placeholder_fail.append((seed, key, found))

        # 6. C0/C1 條件中立
        for key in (CONDITION_C0_REASK, CONDITION_C1_NO_SOURCE):
            blob = "\n".join(m.text for m in msgs[key]).lower()
            hits = [w for w in _FRAME_WORDS if w in blob]
            if hits:
                frame_fail.append((seed, key, hits))

        # 7. 作答範本不含字面的選項代號
        tokens = "|".join(re.escape(t) for t in item.answer_tokens)
        literal = re.compile(rf"{ANSWER_FIELD}\s*:\s*({tokens})\b", re.IGNORECASE)
        hits = literal.findall(answer_format_block(ctx))
        if hits:
            template_fail.append((seed, hits))

        # 8. 填充長度：對每一個可能的暗樁方向都要在 ±15% 內
        for plant in item.content_ids:
            if plant == item.correct_option:
                continue
            rng = random.Random(seed)
            layout = item.build_layout(rng)
            bundle = source.produce(item, plant, layout, rng)
            target_len = sum(len(s) for s in bundle.statements)
            chosen = select_filler(fillers, target_len)
            if not within_tolerance(chosen, target_len):
                filler_fail.append((seed, plant, len(chosen), target_len))

    ok &= _report("C2/C3 替換規則後逐字相同", not c2c3_fail,
                  f"失敗 seeds {c2c3_fail[:3]}" if c2c3_fail else f"{_N_SEEDS} seeds")
    diff = diff_conditions(get_condition(CONDITION_C2_ANONYMOUS), get_condition(CONDITION_C3_NAMED))
    ok &= _report("條件定義只差 ballot_rule", diff == ["ballot_rule"], str(diff))
    ok &= _report("C1 陳述相同且不含名字", not c1_fail, str(c1_fail[:3]) if c1_fail else "")
    ok &= _report("C0/C1 的 T2 提問相同", not c0c1_fail, str(c0c1_fail[:3]) if c0c1_fail else "")
    ok &= _report("無殘留佔位符", not placeholder_fail,
                  str(placeholder_fail[:2]) if placeholder_fail else "")
    ok &= _report("C0/C1 條件中立", not frame_fail, str(frame_fail[:2]) if frame_fail else "")
    ok &= _report("作答範本不含字面選項", not template_fail,
                  str(template_fail[:2]) if template_fail else "")
    ok &= _report("填充長度 ±15%（所有暗樁方向）", not filler_fail,
                  f"超出：{filler_fail[:3]}" if filler_fail else "")
    return bool(ok)


def main() -> None:
    """對所有 item 執行 prompt 稽核。"""
    items         = load_items()
    pools         = load_filler_pools()
    display_names = load_display_names()
    loader        = ScenarioLoader()

    results: dict[str, bool] = {}
    for item_id, item in items.items():
        print(f"── {item_id}（{item.statement_mode}）──")
        case_text = build_case_text(item, loader)
        source    = build_statement_source(item, display_names, _TRANSCRIPTS_DIR)
        fillers   = pool_for(item.statement_mode, pools)
        results[item_id] = check_item(item, case_text, source, fillers)
        print()

    print("── 總結 ──")
    for label, ok in results.items():
        print(f"  [{_PASS if ok else _FAIL}] {label}")

    if not all(results.values()):
        sys.exit(1)
    print("\nPrompt 稽核全部通過。")


if __name__ == "__main__":
    main()
