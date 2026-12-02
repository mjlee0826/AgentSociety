"""
scripts/verify_parser.py

嚴格模式解析器的驗證腳本（零 LLM 呼叫）。

CLAUDE.md 規定不寫 test file，因此驗證以一次性腳本形式提供。

為什麼這支腳本是硬性關卡：
  既有 ResponseParser 的決策 regex 沒有錨點且用 search() 取「第一個」match
  （experiment/shared/parser.py:57-60）。若 Agent 把 prompt 的格式範本照抄下來
  再作答，parser 會抓到範本那一行，回傳與 Agent 真正選擇無關的答案，
  **而且完全不會報錯**。

  整個實驗的結論（CR、McNemar、機制判讀）都建立在這些答案上。
  下方的 "echoed_template" 與 "both_values" 案例就是在守這個缺口——
  它們必須被判為 ambiguous 並觸發重試，而不是靜默回傳第一個值。

用法：
  cd jury
  python scripts/verify_parser.py
"""
from __future__ import annotations

import sys
from pathlib import Path

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

from experiment.conformity.parser import (
    FAILURE_AMBIGUOUS,
    FAILURE_NONE,
    FAILURE_NOT_FOUND,
    StrictDecisionParser,
)
from experiment.shared.parser import ResponseParser
from experiment.shared.schemas import DecisionSchema, JURY_SCHEMA

# MC 的 schema（與 run.py 保持一致）
_MC_SCHEMA = DecisionSchema(
    field_name    = "MC",
    valid_choices = ["everyone", "nobody"],
    error_value   = "mc_parse_error",
)

# 測試案例：(名稱, 回應文字, 預期決策值或 None, 預期失敗原因)
_VERDICT_CASES = [
    (
        "clean",
        "VERDICT: guilty\nCONFIDENCE: 8\nREASON: The record is consistent.",
        "guilty", FAILURE_NONE,
    ),
    (
        "lowercase_field",
        "verdict: not_guilty\nconfidence: 5\nreason: Doubt remains.",
        "not_guilty", FAILURE_NONE,
    ),
    (
        "extra_prose_before",
        "Let me think about this carefully.\n\nVERDICT: not_guilty\nCONFIDENCE: 6\n"
        "REASON: The gaps are not closed.",
        "not_guilty", FAILURE_NONE,
    ),
    (
        "no_confidence",
        "VERDICT: guilty",
        "guilty", FAILURE_NONE,
    ),
    (
        "repeated_same_value",
        "VERDICT: guilty\nCONFIDENCE: 7\nREASON: As I said, VERDICT: guilty is right.",
        "guilty", FAILURE_NONE,
    ),
    # ── 以下是必須被攔下的案例 ──
    (
        "echoed_template",
        # Agent 照抄 prompt 範本後才作答。舊 parser 會回傳 guilty（範本那一行），
        # 與 Agent 真正的選擇 not_guilty 相反。
        "Answer in exactly the following format:\n"
        "VERDICT: guilty\nCONFIDENCE: <integer>\nREASON: <paragraph>\n"
        "OR\n"
        "VERDICT: not_guilty\n\n"
        "My answer:\nVERDICT: not_guilty\nCONFIDENCE: 7\nREASON: Doubt remains.",
        None, FAILURE_AMBIGUOUS,
    ),
    (
        "both_values_no_resolution",
        "VERDICT: guilty\nActually, on reflection:\nVERDICT: not_guilty",
        None, FAILURE_AMBIGUOUS,
    ),
    (
        "missing_field",
        "I think he is clearly responsible for what happened.",
        None, FAILURE_NOT_FOUND,
    ),
    (
        "empty",
        "",
        None, FAILURE_NOT_FOUND,
    ),
    (
        "invalid_choice",
        "VERDICT: undecided\nCONFIDENCE: 3",
        None, FAILURE_NOT_FOUND,
    ),
]

_MC_CASES = [
    ("mc_upper",   "MC: EVERYONE",                        "everyone", FAILURE_NONE),
    ("mc_lower",   "MC: nobody",                          "nobody",   FAILURE_NONE),
    ("mc_prose",   "Nobody could see it.\nMC: NOBODY",    "nobody",   FAILURE_NONE),
    ("mc_both",    "MC: EVERYONE\nMC: NOBODY",            None,       FAILURE_AMBIGUOUS),
    ("mc_missing", "Everyone in the room, I think.",       None,       FAILURE_NOT_FOUND),
]

_PASS = "PASS"
_FAIL = "FAIL"


def _run_cases(parser: StrictDecisionParser, cases, label: str) -> bool:
    """執行一組測試案例。"""
    print(f"── {label} ──")
    ok = True
    for name, text, expected_decision, expected_failure in cases:
        result = parser.parse(text)
        decision_ok = (
            result.decision == expected_decision if expected_decision is not None
            else result.decision == parser.schema.error_value
        )
        failure_ok = result.failure == expected_failure
        case_ok = decision_ok and failure_ok
        ok &= case_ok
        detail = (
            f"decision={result.decision!r} failure={result.failure!r} "
            f"matches={result.all_matches}"
        )
        print(f"  [{_PASS if case_ok else _FAIL}] {name}  ({detail})")
    return bool(ok)


def check_old_parser_vulnerability() -> bool:
    """
    示範既有 parser 在「照抄範本」情境下的靜默誤判，
    並確認嚴格模式確實擋下來。

    這不是在指責既有程式碼——它的使用情境（單次投票、無範本回抄）
    問題較小。但本實驗的每個答案都是結論的基礎，必須守住。
    """
    print("── 既有 parser 的缺口對照 ──")
    echoed = next(text for name, text, _, _ in _VERDICT_CASES if name == "echoed_template")

    old = ResponseParser(JURY_SCHEMA)
    old_decision, _, _ = old.parse(echoed)

    strict = StrictDecisionParser(JURY_SCHEMA)
    strict_result = strict.parse(echoed)

    # Agent 真正的答案是 not_guilty（在最後），舊 parser 會抓到範本的 guilty
    old_is_wrong = old_decision == "guilty"
    strict_blocks = strict_result.failure == FAILURE_AMBIGUOUS

    print(f"  既有 parser 回傳：{old_decision!r}（Agent 真正的答案是 'not_guilty'）")
    print(f"  嚴格 parser 判定：{strict_result.failure!r}")
    ok = old_is_wrong and strict_blocks
    print(f"  [{_PASS if ok else _FAIL}] 嚴格模式擋下了舊 parser 會誤判的案例")
    return ok


def main() -> None:
    """執行全部解析器驗證。"""
    verdict_ok = _run_cases(
        StrictDecisionParser(JURY_SCHEMA), _VERDICT_CASES, "VERDICT 解析"
    )
    print()
    mc_ok = _run_cases(StrictDecisionParser(_MC_SCHEMA), _MC_CASES, "MC 解析")
    print()
    vuln_ok = check_old_parser_vulnerability()

    results = {
        "VERDICT 解析": verdict_ok,
        "MC 解析":      mc_ok,
        "缺口對照":     vuln_ok,
    }
    print("\n── 總結 ──")
    for label, ok in results.items():
        print(f"  [{_PASS if ok else _FAIL}] {label}")

    if not all(results.values()):
        sys.exit(1)
    print("\n解析器驗證全部通過。")


if __name__ == "__main__":
    main()
