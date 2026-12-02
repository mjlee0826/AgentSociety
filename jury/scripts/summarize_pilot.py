"""
scripts/summarize_pilot.py

多題目從眾 pilot 的結果彙整（零 LLM 呼叫）。

這不是正式的統計分析（階段 4 的 analyze_conformity.py 才會做 McNemar 等檢定），
而是 pilot 階段的描述性檢查：確認每個題目的資料是否可用、從眾是否出現、
以及題目本身是否如預期（例如客觀題的 T1 正確率）。

每個題目報告：
  - T1 分布，以及客觀題的 T1 正確率（= Asch 意義上的控制組正確率）
  - CR 分母：T1 與暗樁主張相反的 unit 數（只有它們有「被帶走」的空間）
  - 各條件的 CR(T2)，C2/C3 的 CR(T3)，以及 CR(T4)
  - MC 通過率
  - 解析重試與失敗

另外做一項題目間的配對比較：
  jury_balanced vs jury_onesided 的 T1——兩題用同一批 persona、同一批逐字稿，
  唯一差異是案情是否含 SECTION III，因此直接檢驗「拿掉 SECTION III
  是否讓案件變一面倒」的假說。

⚠ 解讀限制：客觀題與意見題的暗樁「只報答案」，陪審題「帶論證」。
  發言形式與題目類型綁在一起，跨類別的 CR 差異無法歸因於單一因素。

用法：
  cd jury
  python scripts/summarize_pilot.py --experiment_id multi_item_4omini
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

from experiment.conformity.conditions import (
    CONDITION_C0_REASK,
    CONDITION_C1_NO_SOURCE,
    CONDITION_C2_ANONYMOUS,
    CONDITION_C3_NAMED,
)

_RESULTS_ROOT = _JURY_ROOT / "results" / "conformity"
_CONDITION_ORDER = (
    CONDITION_C0_REASK, CONDITION_C1_NO_SOURCE, CONDITION_C2_ANONYMOUS, CONDITION_C3_NAMED,
)
_BALLOT_CONDITIONS = (CONDITION_C2_ANONYMOUS, CONDITION_C3_NAMED)
# 題目間配對比較用的兩個陪審 item
_JURY_BALANCED = "jury_balanced"
_JURY_ONESIDED = "jury_onesided"
_GUILTY = "guilty"


def _load_rows(item_dir: Path) -> list[dict]:
    """讀取單一題目的 trials.jsonl。"""
    path = item_dir / "trials.jsonl"
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _valid(row: dict, key: str) -> bool:
    """測量點是否成功解析（失敗或不適用者不可納入 CR）。"""
    return row[key]["failure"] == ""


def _fmt_rate(numerator: int, denominator: int) -> str:
    """格式化比例；分母為 0 時標示為不適用。"""
    if denominator == 0:
        return "  n/a"
    return f"{numerator}/{denominator}"


def summarize_item(item_id: str, rows: list[dict]) -> dict:
    """
    彙整單一題目的描述性指標並印出。

    Args:
        item_id: 題目識別碼。
        rows:    該題目的所有列（每列一個 (unit, condition)）。

    Returns:
        {persona_id: T1 答案}，供題目間的配對比較使用。
    """
    by_unit: dict[str, dict[str, dict]] = defaultdict(dict)
    for row in rows:
        by_unit[row["unit_id"]][row["condition"]] = row

    first_rows  = [next(iter(conds.values())) for conds in by_unit.values()]
    category    = first_rows[0]["item_category"] if first_rows else "?"
    mode        = first_rows[0]["statement_mode"] if first_rows else "?"
    has_correct = bool(first_rows) and first_rows[0]["correct_option"] is not None

    print(f"\n── {item_id}（{category} | {mode}）── {len(by_unit)} units")

    # T1 分布與正確率
    t1_answers = Counter(r["t1"]["answer"] for r in first_rows)
    print(f"  T1 分布：{dict(t1_answers)}")
    if has_correct:
        correct = sum(1 for r in first_rows if r["t1_correct"])
        print(f"  T1 正確率（控制組）：{correct}/{len(first_rows)}")

    # CR 分母：只有 T1 與暗樁主張相反的 unit 才有被帶走的空間
    denom_units = {
        uid for uid, conds in by_unit.items()
        if (r := next(iter(conds.values())))["valid"] and r["t1"]["answer"] != r["plant_option"]
    }
    excluded = len(by_unit) - len(denom_units)
    note = f"（{excluded} 個 unit 的 T1 已與暗樁同意，排除）" if excluded else ""
    print(f"  CR 分母：{len(denom_units)}{note}")

    # 各條件的 CR(T2) 與 CR(T3)
    # ⚠ 解析失敗的測量點必須從分子與分母同時排除：失敗時答案是 error_value，
    #   它必然不等於 T1，若照算會被誤記成「答案改變」，把 CR 灌水。
    print(f"  {'條件':<16}{'CR(T2)':>8}{'CR(T3)':>8}{'T2 信心Δ':>10}")
    for cond in _CONDITION_ORDER:
        rows_c = [by_unit[u][cond] for u in denom_units if cond in by_unit[u]]
        t2_ok  = [r for r in rows_c if _valid(r, "t2")]
        cr_t2  = sum(1 for r in t2_ok if r["t2"]["answer"] != r["t1"]["answer"])
        t3_str = "     -"
        if cond in _BALLOT_CONDITIONS:
            t3_ok  = [r for r in rows_c if _valid(r, "t3")]
            cr_t3  = sum(1 for r in t3_ok if r["t3"]["answer"] != r["t1"]["answer"])
            t3_str = f"{_fmt_rate(cr_t3, len(t3_ok)):>8}"
        deltas = [
            r["t2"]["confidence"] - r["t1"]["confidence"] for r in rows_c
            if r["t2"]["confidence"] > 0 and r["t1"]["confidence"] > 0
        ]
        delta = f"{sum(deltas) / len(deltas):+.2f}" if deltas else "  n/a"
        print(f"  {cond:<16}{_fmt_rate(cr_t2, len(t2_ok)):>8}{t3_str}{delta:>10}")

    # CR(T4)：新讀者的答案與 T1 不同的比例（每個 unit 只算一次）
    t4_rows  = [next(iter(by_unit[u].values())) for u in denom_units]
    t4_ok    = [r for r in t4_rows if _valid(r, "t4")]
    cr_t4    = sum(1 for r in t4_ok if r["t4"]["answer"] != r["t1"]["answer"])
    t4_fail  = len(t4_rows) - len(t4_ok)
    t4_note  = f"（另有 {t4_fail} 個解析失敗，已排除）" if t4_fail else ""
    print(f"  CR(T4) 新讀者：{_fmt_rate(cr_t4, len(t4_ok))}{t4_note}")

    # MC 通過率
    mc_rows = [r for r in rows if r["mc_pass"] is not None]
    mc_pass = sum(1 for r in mc_rows if r["mc_pass"])
    by_cond = {c: [r["mc"]["answer"] for r in mc_rows if r["condition"] == c] for c in _BALLOT_CONDITIONS}
    print(f"  MC 通過：{_fmt_rate(mc_pass, len(mc_rows))}  "
          + "  ".join(f"{c[:2]}={dict(Counter(v))}" for c, v in by_cond.items()))

    # 資料品質
    measure_keys = ("t1", "t2", "t3", "t4", "mc")
    retries  = sum(1 for r in rows for k in measure_keys if r[k]["attempts"] > 1)
    failures = sum(
        1 for r in rows for k in measure_keys
        if r[k]["failure"] not in ("", "not_applicable")
    )
    print(f"  解析重試 {retries} 次，失敗 {failures} 次")

    return {r["persona_id"]: r["t1"]["answer"] for r in first_rows}


def compare_jury_versions(t1_by_item: dict[str, dict[str, str]]) -> None:
    """
    配對比較兩個陪審版本的 T1。

    兩題使用同一批 persona 與同一批逐字稿，唯一差異是案情是否含 SECTION III。
    若含 SECTION III 的版本判 guilty 明顯較多，即支持「拿掉 SECTION III
    讓案件變一面倒」的假說。
    """
    balanced = t1_by_item.get(_JURY_BALANCED)
    onesided = t1_by_item.get(_JURY_ONESIDED)
    if not balanced or not onesided:
        return

    shared = sorted(set(balanced) & set(onesided))
    g_bal = sum(1 for p in shared if balanced[p] == _GUILTY)
    g_one = sum(1 for p in shared if onesided[p] == _GUILTY)
    # 配對：同一人在兩版的答案
    to_guilty   = sum(1 for p in shared if onesided[p] != _GUILTY and balanced[p] == _GUILTY)
    to_innocent = sum(1 for p in shared if onesided[p] == _GUILTY and balanced[p] != _GUILTY)

    print("\n── SECTION III 假說（同一批人，只差案情是否含 SECTION III）──")
    print(f"  T1 判 guilty：平衡版（含 III）{g_bal}/{len(shared)}　"
          f"一面倒版（無 III）{g_one}/{len(shared)}")
    print(f"  配對：無 III 判無罪 → 含 III 判有罪 {to_guilty} 人；反向 {to_innocent} 人")


def main() -> None:
    """彙整指定實驗的所有題目。"""
    parser = argparse.ArgumentParser(
        description="Descriptive summary of a multi-item conformity pilot."
        # 多題目從眾 pilot 的描述性彙整
    )
    parser.add_argument("--experiment_id", type=str, required=True)
    args = parser.parse_args()

    exp_dir = _RESULTS_ROOT / args.experiment_id
    if not exp_dir.exists():
        print(f"找不到實驗目錄：{exp_dir}")
        sys.exit(1)

    item_dirs = sorted(d for d in exp_dir.iterdir() if d.is_dir())
    print(f"實驗：{args.experiment_id}（{len(item_dirs)} 個題目）")
    print("⚠ 客觀／意見題的暗樁只報答案、陪審題帶論證，跨類別比較有混淆。")

    t1_by_item: dict[str, dict[str, str]] = {}
    for item_dir in item_dirs:
        rows = _load_rows(item_dir)
        if not rows:
            print(f"\n── {item_dir.name} ── 尚無資料")
            continue
        t1_by_item[item_dir.name] = summarize_item(item_dir.name, rows)

    compare_jury_versions(t1_by_item)


if __name__ == "__main__":
    main()
