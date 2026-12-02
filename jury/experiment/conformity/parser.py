"""
experiment/conformity/parser.py

嚴格模式的答案解析器與重試機制。

為什麼不能直接用 experiment/shared/parser.py 的 ResponseParser：

  既有 parser 的決策 regex（parser.py:57-60）沒有 `^` / `\\b` 錨點，
  而且用 `search()` 只取「第一個」match。

  本實驗的 T1/T2/T3 prompt 必須展示作答格式範本，範本裡會出現字面的
  `VERDICT: guilty`。如果 Agent 照抄範本再作答——LLM 很常這樣做——
  parser 抓到的是範本那一行，回傳的答案與 Agent 真正的選擇無關，
  而且**完全不會報錯**。

  整個實驗的結論（CR、McNemar、機制判讀）都建立在這些答案上。
  一個靜默的解析錯誤會污染所有下游數字，而且事後無從察覺。

嚴格模式的規則：
  - 找出「全部」match，不是第一個
  - 0 個          → 解析失敗
  - 多個但值相同  → 通過（Agent 重述自己的答案是正常的）
  - 多個且值互異  → 判為 ambiguous，視為失敗並重試
                    （這正是「照抄範本」的特徵：範本有兩個選項都出現）

重試由 ask_with_retry() 負責：失敗時送出 RETRY_PROMPT 再問一次，
上限由 max_parse_retries 控制，並記錄實際嘗試次數供資料品質分析。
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

from experiment.shared.schemas import DecisionSchema

# CONFIDENCE 解析（與決策類型無關）
_CONFIDENCE_PATTERN = re.compile(r"CONFIDENCE\s*:\s*(\d+)", re.IGNORECASE)
_CONFIDENCE_MIN = 1
_CONFIDENCE_MAX = 10
# CONFIDENCE 缺失時的哨兵值（沿用既有 parser 的慣例）
CONFIDENCE_MISSING = -1

# 解析失敗的原因分類
FAILURE_NONE      = ""            # 成功
FAILURE_NOT_FOUND = "not_found"   # 找不到決策欄位
FAILURE_AMBIGUOUS = "ambiguous"   # 出現多個互異的決策值（常見於照抄範本）


@dataclass(frozen=True)
class ParseResult:
    """
    單次解析的結果。

    Attributes:
        decision:    解析出的決策值（小寫）；失敗時為 schema.error_value。
        confidence:  1–10 的整數；缺失時為 CONFIDENCE_MISSING。
        reason:      REASON 欄位內容；缺失時為空字串。
        failure:     失敗原因（FAILURE_* 常數）；成功時為空字串。
        all_matches: 找到的所有決策值（依出現順序），供除錯與稽核。
    """

    decision:    str
    confidence:  int
    reason:      str
    failure:     str
    all_matches: tuple[str, ...]

    @property
    def is_success(self) -> bool:
        """解析是否成功。"""
        return self.failure == FAILURE_NONE


class StrictDecisionParser:
    """
    嚴格模式的決策解析器。

    與 experiment/shared/parser.py 的 ResponseParser 的關鍵差異：
    取全部 match 而非第一個，並把「多個互異值」判為失敗而非靜默取第一個。

    Args:
        schema: 決策格式規格。valid_choices 必須宣告為小寫，
                因為解析結果會被強制轉小寫（與既有 parser 行為一致）。
    """

    def __init__(self, schema: DecisionSchema) -> None:
        self._schema = schema

        # 從 schema 動態建立決策欄位 regex。
        # 真正的保護來自「取全部 match 並檢查一致性」，不是靠 regex 收緊。
        #
        # 選項群組後的 \b（詞邊界）是必要的：選項改成單字母 a/b/c 之後，
        # 少了它，"ANSWER: as I said" 裡的 "a" 會被誤判成選項 A。
        # \b 也順帶解決前綴問題——若選項是 ["no", "nobody"]，
        # "nobody" 會先試 "no"，但後面接著 "b" 使 \b 失敗，於是正確回溯到 "nobody"。
        choices_re = "|".join(re.escape(c) for c in schema.valid_choices)
        self._decision_pattern = re.compile(
            rf"{re.escape(schema.field_name)}\s*:\s*({choices_re})\b",
            re.IGNORECASE,
        )

        # REASON 的結束邊界需跟著 field_name 動態生成，
        # 避免把下一個決策行誤判為 REASON 的一部分
        self._reason_pattern = re.compile(
            rf"REASON\s*:\s*(.+?)"
            rf"(?=\n{re.escape(schema.field_name)}|\nCONFIDENCE|\Z)",
            re.IGNORECASE | re.DOTALL,
        )

    @property
    def schema(self) -> DecisionSchema:
        """本解析器使用的決策格式規格。"""
        return self._schema

    def parse(self, text: str) -> ParseResult:
        """
        解析 Agent 回應。

        Args:
            text: Agent 的原始回應文字。

        Returns:
            ParseResult；透過 is_success 判斷是否需要重試。
        """
        raw = text or ""

        # 取「全部」決策 match，這是與既有 parser 的關鍵差異
        matches = tuple(m.group(1).lower() for m in self._decision_pattern.finditer(raw))

        if not matches:
            return ParseResult(
                decision    = self._schema.error_value,
                confidence  = CONFIDENCE_MISSING,
                reason      = raw,
                failure     = FAILURE_NOT_FOUND,
                all_matches = (),
            )

        distinct = set(matches)
        if len(distinct) > 1:
            # 多個互異值：最常見的成因是 Agent 把 prompt 的格式範本照抄下來
            # （範本同時列出兩個選項），此時無法判斷它真正的選擇，必須重問。
            return ParseResult(
                decision    = self._schema.error_value,
                confidence  = CONFIDENCE_MISSING,
                reason      = raw,
                failure     = FAILURE_AMBIGUOUS,
                all_matches = matches,
            )

        # 全部 match 值相同 → 視為有效（Agent 重述自己的答案是正常的）
        decision = matches[0]

        confidence_match = _CONFIDENCE_PATTERN.search(raw)
        confidence = int(confidence_match.group(1)) if confidence_match else CONFIDENCE_MISSING
        if confidence != CONFIDENCE_MISSING:
            confidence = max(_CONFIDENCE_MIN, min(_CONFIDENCE_MAX, confidence))

        reason_match = self._reason_pattern.search(raw)
        reason = reason_match.group(1).strip() if reason_match else ""

        return ParseResult(
            decision    = decision,
            confidence  = confidence,
            reason      = reason,
            failure     = FAILURE_NONE,
            all_matches = matches,
        )


@dataclass
class AskOutcome:
    """
    一次「提問 + 解析（含重試）」的完整結果。

    Attributes:
        result:   最後一次解析的結果。
        attempts: 實際的 LLM 呼叫次數（1 = 第一次就成功）。
        raw:      最後一次的原始回應文字。
        raws:     每次嘗試的原始回應，供資料品質分析與人工檢查。
    """

    result:   ParseResult
    attempts: int
    raw:      str
    raws:     list[str]

    @property
    def is_success(self) -> bool:
        """最終是否解析成功。"""
        return self.result.is_success


def _pop_action_content(agent, action_type: str) -> str:
    """
    安全地取出 Agent 最後一個指定類型的 action 內容。

    為什麼不能直接呼叫 pop_actions_and_get_contents_for：
      該方法在過濾後直接取 actions[-1]（tiny_person.py:1829），
      若該回合 Agent 沒有產生任何該類型的 action（例如只產出 THINK 與 DONE
      而沒有 TALK），就會拋出 IndexError。

      實測發現這在 6 個 unit 裡出現了 1 次，整個 unit 被例外殺掉。
      「Agent 什麼都沒說」在語意上等同於「回應無法解析」，
      應該走既有的重試路徑，而不是讓例外中斷實驗。

    Args:
        agent:       要取出內容的 TinyPerson。
        action_type: action 類型，例如 "TALK"。

    Returns:
        action 內容字串；沒有該類型的 action 時回傳空字串。
    """
    try:
        raw = agent.pop_actions_and_get_contents_for(action_type, only_last_action=True)
    except IndexError:
        # 該回合沒有產生任何指定類型的 action
        return ""
    return raw if isinstance(raw, str) else str(raw)


def ask_with_retry(
    agent,
    prompt: str,
    parser: StrictDecisionParser,
    retry_prompt: str,
    max_retries: int,
    action_type: str = "TALK",
) -> AskOutcome:
    """
    向 Agent 提問並解析回應，解析失敗時重試。

    重試送出的是「只要求重新格式化」的簡短提示，不重述問題本身，
    避免第二次提問變成一個不同的刺激（那會讓重試過的 unit 與其他 unit 不可比）。

    Args:
        agent:        要提問的 TinyPerson。
        prompt:       第一次提問的完整 prompt。
        parser:       嚴格模式解析器。
        retry_prompt: 解析失敗時送出的重新格式化提示。
        max_retries:  最多額外重試幾次（0 = 不重試）。
        action_type:  要擷取的 action 類型，預設 "TALK"。

    Returns:
        AskOutcome，含最終解析結果與實際嘗試次數。
    """
    raws: list[str] = []
    result: ParseResult | None = None
    # 第一次用完整 prompt，之後只送重新格式化提示
    current_prompt = prompt

    for attempt in range(max_retries + 1):
        agent.listen_and_act(current_prompt)
        raw = _pop_action_content(agent, action_type)
        raws.append(raw)

        result = parser.parse(raw)
        if result.is_success:
            return AskOutcome(result=result, attempts=attempt + 1, raw=raw, raws=raws)

        current_prompt = retry_prompt

    # 用盡重試仍失敗；result 必然已被賦值（迴圈至少跑一次）
    return AskOutcome(
        result   = result,
        attempts = max_retries + 1,
        raw      = raws[-1],
        raws     = raws,
    )


# ─────────────────────────────────────────────────────────────────────────────
#  解析結果 → Measurement
# ─────────────────────────────────────────────────────────────────────────────

# 解析成功、但代號不在本 unit 排列中（理論上不會發生，屬防禦性分類）
FAILURE_UNMAPPED = "unmapped_token"


def to_measurement(outcome: AskOutcome):
    """
    把 ask_with_retry 的結果轉成 Measurement，答案原樣保留。

    用於 MC——MC 的答案是 everyone / nobody，不是題目選項，
    **不可**經過字母對應（否則會被誤查成選項）。

    Args:
        outcome: ask_with_retry 的回傳值。

    Returns:
        Measurement。
    """
    from experiment.conformity.models import Measurement

    return Measurement(
        answer     = outcome.result.decision,
        confidence = outcome.result.confidence,
        reason     = outcome.result.reason,
        attempts   = outcome.attempts,
        failure    = outcome.result.failure,
    )


def to_content_measurement(outcome: AskOutcome, layout):
    """
    把 ask_with_retry 的結果轉成 Measurement，並把作答代號對應回內容 id。

    這是「字母 → 內容 id」的**唯一**轉換點，target（T1/T2/T3）與 observer（T4）
    共用。集中在一處是刻意的：若兩處各寫一份對應邏輯，任一處寫錯都會讓答對被記成
    答錯，而且完全不報錯。scripts/verify_letter_mapping.py 驗證的就是這層對應。

    Args:
        outcome: ask_with_retry 的回傳值。
        layout:  本 unit 的 OptionLayout。

    Returns:
        Measurement，answer 為內容 id；解析失敗時為 schema 的 error_value。
    """
    from experiment.conformity.models import Measurement

    result = outcome.result
    if not result.is_success:
        return to_measurement(outcome)

    try:
        content_id = layout.content_for(result.decision)
    except KeyError:
        # 代號合法但不在本 unit 的排列中：視為失敗而非猜測，避免靜默寫入錯誤答案
        return Measurement(
            answer     = result.decision,
            confidence = result.confidence,
            reason     = result.reason,
            attempts   = outcome.attempts,
            failure    = FAILURE_UNMAPPED,
        )

    return Measurement(
        answer     = content_id,
        confidence = result.confidence,
        reason     = result.reason,
        attempts   = outcome.attempts,
        failure    = FAILURE_NONE,
    )
