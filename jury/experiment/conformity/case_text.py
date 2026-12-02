"""
experiment/conformity/case_text.py

從 Scenario.description_en 抽出「乾淨案情文字」。

為什麼需要這個模組：
  config/scenarios.yaml 裡的 description_en 是為「群體討論實驗」寫的完整簡報，
  包含五個 SECTION：

    SECTION I   — 案情敘述                 ← 永遠保留
    SECTION II  — 法院認定的既定事實         ← 永遠保留
    SECTION III — 陪審員的任務（兩方論點並陳） ← 可選：keep_until="IV" 時保留
    SECTION IV  — 討論限制                  ← 程序性，永不保留
    SECTION V   — 強制裁決格式               ← 會與本實驗的作答格式打架，永不保留

  截斷點可設定：jury_onesided 截在 III（保留 I–II），jury_balanced 截在 IV（保留 I–III）。
  兩者的對照正是用來檢驗「拿掉 SECTION III 是否讓案件變一面倒」。

設計原則：
  抽取結果「不」寫回 Scenario 物件。ScenarioValidator 對陪審團情境強制要求
  description_en 必須包含 "DELIBERATION CONSTRAINTS" / "MANDATORY VERDICT FORMAT"
  等標記（scenarios/validator.py:34-38），抽掉這些段落後就無法通過驗證。
  本模組因此獨立於 Scenario 之外運作，只讀不寫。

  抽取失敗一律拋例外，絕不靜默降級為「回傳全文」——那會讓衝突的格式指示
  悄悄混進實驗而不被發現。
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

from scenarios.models import Scenario

# SECTION 標題的分隔線：U+2500 BOX DRAWINGS LIGHT HORIZONTAL，固定 69 個
_SECTION_RULE_CHAR   = "─"
_SECTION_RULE_LENGTH = 69

# SECTION 標頭格式：69 個分隔線 + 標題行 + 69 個分隔線
# 必須用行首錨點與大寫 SECTION，否則會誤中內文中的 "intersection" 等字
# Must anchor at line start with uppercase SECTION, otherwise it matches
# substrings such as "intersection" inside the narrative
_SECTION_PATTERN = re.compile(
    rf"^{_SECTION_RULE_CHAR}{{{_SECTION_RULE_LENGTH}}}\n"
    rf"SECTION ([IVX]+): (.+)\n"
    rf"{_SECTION_RULE_CHAR}{{{_SECTION_RULE_LENGTH}}}\n",
    re.MULTILINE,
)

# 抽取的起點段落
_FIRST_SECTION_NUMERAL = "I"
# 預設的結束界線：截斷在這個段落之前。
# 預設 "III" 為保留 I–II 的原始行為；jury_balanced 會傳 "IV" 以保留 SECTION III。
#
# ⚠ 為什麼截斷點必須可設定（pilot 發現的教訓）：
#   最初把 III/IV/V 一起丟掉，理由是它們是群體討論的格式指示。但 IV（討論限制）
#   與 V（裁決格式）才是程序性的；III 是案件的平衡框架，而且是全文唯一明確陳述
#   「支持定罪」論點（ON ONE SIDE）的段落。拿掉它，案件可能變成一面倒的同情故事。
DEFAULT_STOP_SECTION_NUMERAL = "III"

# 行尾多餘空白
_TRAILING_SPACE_PATTERN = re.compile(r"[ \t]+$", re.MULTILINE)
# 三個以上連續換行，壓成標準的段落間距（兩個換行）
_EXCESS_BLANK_LINES_PATTERN = re.compile(r"\n{3,}")


class CaseTextExtractionError(RuntimeError):
    """案情文字抽取失敗，附帶具體原因與可用的段落清單。"""

    def __init__(self, scenario_id: str, reason: str, found: list[str]) -> None:
        self.scenario_id = scenario_id
        self.reason      = reason
        self.found       = found
        super().__init__(
            f"Failed to extract case text from scenario '{scenario_id}': {reason}. "
            f"Sections found: {found or 'none'}"
        )


@dataclass(frozen=True)
class SectionSpan:
    """
    description_en 中單一 SECTION 的位置資訊。

    Attributes:
        numeral:      羅馬數字編號（"I"、"II"、"III"…）。
        title:        段落標題文字（不含 "SECTION N: " 前綴）。
        header_start: 標頭上方分隔線的起始索引。
        body_start:   標頭結束、內文開始的索引。
    """

    numeral:      str
    title:        str
    header_start: int
    body_start:   int


def find_sections(description_en: str) -> list[SectionSpan]:
    """
    掃描 description_en，回傳所有 SECTION 的位置。

    Args:
        description_en: Scenario 的英文完整簡報。

    Returns:
        依出現順序排列的 SectionSpan 列表；找不到任何段落時回傳空列表。
    """
    return [
        SectionSpan(
            numeral      = match.group(1),
            title        = match.group(2).strip(),
            header_start = match.start(),
            body_start   = match.end(),
        )
        for match in _SECTION_PATTERN.finditer(description_en)
    ]


def _minimal_normalize(text: str) -> str:
    """
    最小正規化：只去行尾空白、壓掉多餘空行，保留原始排版。

    刻意「不」收合段落內的硬換行。原文用 box-drawing 字元排版：
      - 案件抬頭以 U+2550（═）框線包住
      - 每個 SECTION 標題以 U+2500（─）分隔線上下夾住
      - SECTION II 的既定事實以 ┌─┐ │ └─┘ 方框標示
    收合換行會把這些框線全部擠成一行，排版當場毀掉。

    保留原排版還有第二個好處：送進 Agent 的案情文字與先前 baseline 實驗
    當時送出的內容逐字相同，跨階段的結果才可比較。

    Args:
        text: 抽取出的原始段落文字。

    Returns:
        正規化後的文字。
    """
    cleaned = _TRAILING_SPACE_PATTERN.sub("", text)
    cleaned = _EXCESS_BLANK_LINES_PATTERN.sub("\n\n", cleaned)
    return cleaned.strip()


def extract_case_text(
    scenario: Scenario,
    *,
    include_preamble: bool = True,
    keep_until: str = DEFAULT_STOP_SECTION_NUMERAL,
) -> str:
    """
    從 Scenario 抽出案情文字，截斷在指定 SECTION 之前。

    keep_until="III"（預設）→ 保留 SECTION I、II（案情與既定事實）
    keep_until="IV"         → 另外保留 SECTION III（案件的平衡框架）
    SECTION IV（討論限制）與 V（裁決格式）是程序性指示，會與本實驗的作答格式衝突，
    因此任何設定都不應保留到它們。

    Args:
        scenario:         要抽取的 Scenario 物件。
        include_preamble: 是否保留 SECTION I 之前的案件抬頭
                          （案號、當事人、罪名），預設保留，它是案件識別資訊。
        keep_until:       截斷在哪個 SECTION 的標頭之前（羅馬數字）。

    Returns:
        英文案情文字。

    Raises:
        CaseTextExtractionError: 找不到 SECTION I 或截斷用的 SECTION 時拋出。
                                 絕不靜默回傳全文——那會讓衝突的格式指示
                                 混進實驗而無人察覺。
    """
    text       = scenario.description_en or ""
    sections   = find_sections(text)
    by_numeral = {s.numeral: s for s in sections}
    found      = [s.numeral for s in sections]

    first_kept = by_numeral.get(_FIRST_SECTION_NUMERAL)
    if first_kept is None:
        raise CaseTextExtractionError(
            scenario.scenario_id,
            f"SECTION {_FIRST_SECTION_NUMERAL} not found",
            found,
        )

    stop = by_numeral.get(keep_until)
    if stop is None:
        raise CaseTextExtractionError(
            scenario.scenario_id,
            f"SECTION {keep_until} not found, cannot determine where to cut",
            found,
        )

    # 起點：保留抬頭時從 0 開始，否則從 SECTION I 的標頭開始
    start = 0 if include_preamble else first_kept.header_start
    body  = text[start:stop.header_start]

    return _minimal_normalize(body)
