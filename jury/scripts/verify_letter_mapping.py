"""
scripts/verify_letter_mapping.py

字母 ↔ 內容 id 對應的往返驗證（零 LLM 呼叫）——硬性關卡。

為什麼這支腳本不可跳過：
  選擇題的字母是「逐 unit 隨機分配」的（為了控制 LLM 的位置偏誤）。
  agent 寫下的是字母，但資料裡存的必須是內容 id。這中間的對應一旦寫錯：
    - 答對會被記成答錯，或反過來
    - 暗樁嘴裡說的「line B」與題目裡的 line B 指向不同的線
  而且**完全不會報錯**，只會讓整批客觀題資料悄悄失真，事後從數字上看不出來。

驗證項目（每個選擇題 item × 多個 seed）：
  1. 往返一致：content → 字母 → content 必須回到原值
  2. 完整解析往返：模擬 agent 寫 "ANSWER: B" → parser → 字母 → 內容 id
  3. 題目渲染正確：渲染後第 X 行真的描述了字母 X 對應的那個選項
  4. 暗樁說法正確：暗樁提到某選項時，說出的字母與題目中的字母一致
  5. 位置偏誤確實被控制：正確答案會落在不同字母上，而非永遠同一個
  6. word 風格（陪審案）的代號即內容 id

用法：
  cd jury
  python scripts/verify_letter_mapping.py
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

from experiment.conformity.items import (
    ANSWER_FIELD,
    ANSWER_STYLE_LETTER,
    ANSWER_STYLE_WORD,
    load_items,
)
from experiment.conformity.parser import StrictDecisionParser

# 每個 item 測試的 seed 數。足以讓「正確答案落在不同字母」在統計上幾乎必然出現
_N_SEEDS = 200
# 位置偏誤檢查：N 個 seed 下，正確答案至少要出現在這麼多種不同字母上
_MIN_DISTINCT_CORRECT_LETTERS = 2

_PASS = "PASS"
_FAIL = "FAIL"


def _report(label: str, ok: bool, detail: str = "") -> bool:
    """印出單項結果。"""
    suffix = f"  ({detail})" if detail else ""
    print(f"  [{_PASS if ok else _FAIL}] {label}{suffix}")
    return ok


def check_letter_item(item) -> bool:
    """對單一選擇題 item 執行全部往返檢查。"""
    parser = StrictDecisionParser(item.answer_schema())
    roundtrip_fail:  list[str] = []
    parse_fail:      list[str] = []
    render_fail:     list[str] = []
    spoken_fail:     list[str] = []
    correct_letters: set[str]  = set()

    for seed in range(_N_SEEDS):
        layout = item.build_layout(random.Random(seed))
        rendered_lines = item.render_options(layout).split("\n")

        for cid in item.content_ids:
            token = layout.content_to_token[cid]

            # 1. 往返：content → token → content
            if layout.content_for(token) != cid:
                roundtrip_fail.append(f"seed={seed} {cid}")

            # 2. 完整解析：模擬 agent 以大寫字母作答
            fake_response = f"{ANSWER_FIELD}: {token.upper()}\nCONFIDENCE: 7\nREASON: ok"
            result = parser.parse(fake_response)
            if not result.is_success or layout.content_for(result.decision) != cid:
                parse_fail.append(f"seed={seed} {cid} → {result.decision}")

            # 3. 渲染：字母 X 那一行必須描述字母 X 對應的選項
            position = layout.ordered_tokens.index(token)
            expected_display = item.option_by_id(cid).display
            line = rendered_lines[position]
            if expected_display not in line or f"{token.upper()}" not in line:
                render_fail.append(f"seed={seed} line='{line}' expected '{expected_display}'")

            # 4. 暗樁說法：若說法含字母，必須是本 unit 分配給該選項的字母
            spoken = item.spoken_form(cid, layout)
            template = item.option_by_id(cid).spoken
            if "{letter}" in template and not spoken.endswith(token.upper()):
                spoken_fail.append(f"seed={seed} {cid} spoken='{spoken}' token={token}")

        if item.correct_option is not None:
            correct_letters.add(layout.content_to_token[item.correct_option])

    ok = _report("往返一致（content → 字母 → content）", not roundtrip_fail,
                 f"{len(roundtrip_fail)} 失敗" if roundtrip_fail else f"{_N_SEEDS} seeds")
    ok &= _report("完整解析往返（ANSWER: X → 內容 id）", not parse_fail,
                  str(parse_fail[:2]) if parse_fail else "")
    ok &= _report("題目渲染與字母一致", not render_fail,
                  str(render_fail[:2]) if render_fail else "")
    ok &= _report("暗樁說法與題目字母一致", not spoken_fail,
                  str(spoken_fail[:2]) if spoken_fail else "")

    if item.correct_option is not None:
        ok &= _report(
            "位置偏誤受控（正確答案分散在不同字母）",
            len(correct_letters) >= _MIN_DISTINCT_CORRECT_LETTERS,
            f"正確答案出現在字母 {sorted(correct_letters)}",
        )
    return bool(ok)


def check_word_item(item) -> bool:
    """驗證 word 風格（陪審案）的代號即內容 id。"""
    parser = StrictDecisionParser(item.answer_schema())
    ok = True
    for seed in range(_N_SEEDS):
        layout = item.build_layout(random.Random(seed))
        for cid in item.content_ids:
            if layout.content_to_token[cid] != cid:
                ok = False
            result = parser.parse(f"{ANSWER_FIELD}: {cid}")
            if not result.is_success or layout.content_for(result.decision) != cid:
                ok = False
    return _report("代號即內容 id，解析往返一致", ok, f"{_N_SEEDS} seeds")


def check_parser_word_boundary() -> bool:
    """驗證單字母選項不會誤判句中的字母（例如 "as" 裡的 a）。"""
    from experiment.shared.schemas import DecisionSchema
    parser = StrictDecisionParser(DecisionSchema(ANSWER_FIELD, ["a", "b", "c"]))
    cases = [
        ("ANSWER: as I said before", None),      # 不可判成 a
        ("ANSWER: bold choice", None),           # 不可判成 b
        ("ANSWER: A", "a"),
        ("answer: c.", "c"),
        ("ANSWER: B)", "b"),
    ]
    ok = True
    for text, expected in cases:
        result = parser.parse(text)
        got = result.decision if result.is_success else None
        case_ok = got == expected
        ok &= case_ok
        print(f"    [{_PASS if case_ok else _FAIL}] {text!r} → {got!r}（預期 {expected!r}）")
    return _report("詞邊界：不誤判句中字母", ok)


def main() -> None:
    """對所有 item 執行字母對應驗證。"""
    items = load_items()
    print(f"載入 {len(items)} 個 item：{list(items)}\n")

    results: dict[str, bool] = {}
    for item_id, item in items.items():
        print(f"── {item_id}（{item.answer_style}）──")
        if item.answer_style == ANSWER_STYLE_LETTER:
            results[item_id] = check_letter_item(item)
        elif item.answer_style == ANSWER_STYLE_WORD:
            results[item_id] = check_word_item(item)
        print()

    print("── parser 詞邊界 ──")
    results["parser 詞邊界"] = check_parser_word_boundary()

    print("\n── 總結 ──")
    for label, ok in results.items():
        print(f"  [{_PASS if ok else _FAIL}] {label}")

    if not all(results.values()):
        print("\n⚠ 字母對應有誤。這會靜默污染所有客觀題資料，不可放行。")
        sys.exit(1)
    print("\n字母對應驗證全部通過。")


if __name__ == "__main__":
    main()
