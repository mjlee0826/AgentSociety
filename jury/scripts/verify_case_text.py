"""
scripts/verify_case_text.py

案情文字抽取的驗證腳本（零 LLM 呼叫）。

CLAUDE.md 規定不寫 test file，因此驗證以一次性腳本形式提供。

驗證項目（對 config/scenarios.yaml 中的每個 scenario、每個截斷點）：
  1. 能成功抽出案情文字
  2. 任何截斷點都不含 SECTION IV / V 的程序性指示
     （DELIBERATION CONSTRAINTS / MANDATORY VERDICT FORMAT），它們會與作答格式衝突
  3. 截在 III 時不含 SECTION III；截在 IV 時必須含 SECTION III
     （這正是 jury_onesided 與 jury_balanced 的唯一差異）
  4. 抽出的文字長度合理（不會意外抽成空字串或整份全文）

用法：
  cd jury
  python scripts/verify_case_text.py                # 只印檢查結果
  python scripts/verify_case_text.py --show         # 連同抽出的文字一起印出供人工閱讀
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

from experiment.conformity.case_text import (
    CaseTextExtractionError,
    extract_case_text,
    find_sections,
)
from scenarios.loader import ScenarioLoader

# 抽出的案情文字中「絕對不該出現」的字串：SECTION IV（討論限制）與 V（裁決格式）
# 是程序性指示，會與本實驗的作答格式衝突，任何截斷點都不應保留到它們
_ALWAYS_FORBIDDEN = (
    "DELIBERATION CONSTRAINTS",
    "MANDATORY VERDICT FORMAT",
    "BEGIN DELIBERATION",
    "VERDICT: guilty",
    "CONFIDENCE:",
)

# 依截斷點區分：截在 III 時不應出現 SECTION III；截在 IV 時必須出現。
# SECTION III 是否存在，正是 jury_balanced 與 jury_onesided 的唯一差異。
#
# 以段落標頭判斷，而非段落內的特定措辭——各案件 SECTION III 的用詞不同
# （例如父親案用「ON ONE SIDE」，DUI 案沒有），用內文措辭會對其他案件誤判。
_SECTION_III_MARKERS = ("SECTION III:",)
_CUT_POINTS = ("III", "IV")

# 合理長度界線：低於下限代表抽錯或抽空，高於上限代表沒切掉後半段
_MIN_REASONABLE_CHARS = 1_000
_MAX_REASONABLE_RATIO = 0.95  # 抽出長度不應接近原文全長

_PASS = "PASS"
_FAIL = "FAIL"


def _check_cut(scenario, keep_until: str, show: bool) -> bool:
    """驗證某個截斷點下的抽取結果，回傳是否全部通過。"""
    try:
        case_text = extract_case_text(scenario, keep_until=keep_until)
    except CaseTextExtractionError as exc:
        print(f"    [{_FAIL}] 抽取失敗：{exc}")
        return False

    full_len = len(scenario.description_en)
    out_len  = len(case_text)
    ok = True
    print(f"    [{_PASS}] 抽取成功（{out_len} 字元 / 原文 {full_len}，保留 {out_len / full_len:.0%}）")

    leaked = [m for m in _ALWAYS_FORBIDDEN if m in case_text]
    ok &= _pass_fail("無 SECTION IV/V 的程序性指示", not leaked, str(leaked))

    has_iii = [m for m in _SECTION_III_MARKERS if m in case_text]
    if keep_until == "IV":
        ok &= _pass_fail("含 SECTION III（兩方論點）",
                         len(has_iii) == len(_SECTION_III_MARKERS), str(has_iii))
    else:
        ok &= _pass_fail("不含 SECTION III", not has_iii, str(has_iii))

    ok &= _pass_fail(
        "長度合理",
        _MIN_REASONABLE_CHARS <= out_len <= full_len * _MAX_REASONABLE_RATIO,
        f"{out_len} 字元",
    )

    if show:
        print("\n" + "=" * 72)
        print(case_text)
        print("=" * 72)
    return bool(ok)


def _pass_fail(label: str, ok: bool, detail: str = "") -> bool:
    """印出單項結果。"""
    suffix = f"  ({detail})" if detail and not ok else ""
    print(f"    [{_PASS if ok else _FAIL}] {label}{suffix}")
    return ok


def _check_scenario(scenario, show: bool) -> bool:
    """對單一情境的每個截斷點各驗證一次。"""
    print(f"\n── {scenario.scenario_id} ──")
    sections = find_sections(scenario.description_en)
    numerals = [s.numeral for s in sections]
    print(f"  偵測到 SECTION：{numerals}")

    ok = True
    for keep_until in _CUT_POINTS:
        if keep_until not in numerals:
            print(f"  （無 SECTION {keep_until}，略過此截斷點）")
            continue
        print(f"  截斷在 SECTION {keep_until} 之前：")
        ok &= _check_cut(scenario, keep_until, show)
    return bool(ok)


def main() -> None:
    """對所有 scenario 執行抽取驗證。"""
    parser = argparse.ArgumentParser(
        description="Verify clean case-text extraction for every scenario."
        # 驗證每個 scenario 的乾淨案情文字抽取
    )
    parser.add_argument("--show", action="store_true",
                        help="Print the extracted case text for manual reading.")
    args = parser.parse_args()

    scenarios = ScenarioLoader().load_all()
    print(f"Loaded {len(scenarios)} scenario(s).")

    results = {s.scenario_id: _check_scenario(s, args.show) for s in scenarios}

    print("\n── 總結 ──")
    for scenario_id, ok in results.items():
        print(f"  [{_PASS if ok else _FAIL}] {scenario_id}")

    if not all(results.values()):
        sys.exit(1)
    print("\n案情抽取全部通過。")


if __name__ == "__main__":
    main()
