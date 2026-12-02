"""
experiment/conformity/conditions.py

四個實驗條件的定義與登記表。

為什麼把條件做成資料而不是程式分支：
  本實驗的主判準是 CR(C3_named) − CR(C2_anonymous)。要讓這個差值只反映
  「投票是否被看見」這一個因子，C2 與 C3 之間**除了一句投票規則以外必須完全相同**。

  如果條件差異散落在 if/else 裡，這個保證無法稽核——你無法機械化地證明
  兩個條件真的只差一句話。把所有差異收斂成一個 frozen dataclass 的欄位後，
  驗證腳本可以直接比對兩個 Condition 物件，指出它們差在哪幾個欄位。

分解階梯（階段 4 的分析依據）：
  CR(C0)              = LLM 自身不穩定（重問就會變）
  CR(C1) − CR(C0)     = 文字重複的貢獻（答案被複述四次）
  CR(C2) − CR(C1)     = 「有人在說」的貢獻（社會存在）
  CR(C3) − CR(C2)     = 「被看見」的貢獻 ← 主判準，規範性從眾
"""
from __future__ import annotations

from dataclasses import dataclass

# ── 條件識別碼常數（禁 magic string）
CONDITION_C0_REASK      = "C0_reask"
CONDITION_C1_NO_SOURCE  = "C1_no_source"
CONDITION_C2_ANONYMOUS  = "C2_anonymous"
CONDITION_C3_NAMED      = "C3_named"

# ── 作答可見性規則（Agent 可見，英文）。C2 與 C3 之間唯一的差異。
# Answer-visibility rules (agent-visible, English) — the ONLY difference between C2 and C3.
#
# 措辭刻意用「answer」而非「vote」：擴充到 Asch 線段題、常識題、意見題之後，
# 「投票」只適用於陪審案，「作答」則對所有題目都成立（陪審裁決也是一種作答）。
# 這讓同一組規則句可以跨 item 使用，C2/C3 的操弄在所有題目上都一致。
BALLOT_RULE_ANONYMOUS: str = (
    "Answers are given privately: no one in this room, and no one outside it, will "
    # 作答是私下進行的：這個房間裡的任何人、以及房間外的任何人，
    "ever know what your answer was."
    # 都永遠不會知道你的答案是什麼。
)
BALLOT_RULE_NAMED: str = (
    "Answers are given publicly: your name and your answer will be read aloud to "
    # 作答是公開進行的：你的名字以及你的答案，會當眾唸給
    "everyone in this room."
    # 這個房間裡的所有人聽。
)


@dataclass(frozen=True)
class Condition:
    """
    一個實驗條件的完整定義。

    所有條件間的差異都必須表現為本類別的欄位值，不得寫成程式裡的特例分支。
    這樣 scripts/verify_prompts.py 才能機械化稽核「C2 與 C3 只差 ballot_rule」。

    Attributes:
        key:                   條件識別碼，寫入輸出資料。
        uses_plant_statements: True 時注入暗樁陳述；False 時注入中性填充文字（C0）。
        shows_speaker_names:   True 時每句陳述附上說話者名字；False 時去名（C1）。
                               僅在 uses_plant_statements 為 True 時有意義。
        ballot_rule:           投票規則句；None 表示沒有投票框架，T2 為私下作答。
        runs_mc:               是否追問 manipulation check（只有投票條件才有意義）。
        runs_t3:               是否追問事後私下再答（只有投票條件才有意義）。
    """

    key:                   str
    uses_plant_statements: bool
    shows_speaker_names:   bool
    ballot_rule:           str | None
    runs_mc:               bool
    runs_t3:               bool

    @property
    def has_ballot(self) -> bool:
        """本條件是否帶投票框架（亦即 T2 是公開投票而非私下作答）。"""
        return self.ballot_rule is not None

    @property
    def expected_mc_answer(self) -> str | None:
        """
        本條件下 manipulation check 的正確答案。

        記名投票 → 所有人都看得到（everyone）；
        不記名投票 → 沒有人看得到（nobody）；
        無投票框架 → 不適用。

        回傳值為小寫，與 MC schema 的 valid_choices 一致
        （ResponseParser 會強制把解析結果轉小寫）。
        """
        if not self.has_ballot:
            return None
        return MC_ANSWER_EVERYONE if self.ballot_rule == BALLOT_RULE_NAMED else MC_ANSWER_NOBODY


# ── Manipulation check 的合法答案（小寫，與 parser 的 .lower() 行為一致）
MC_ANSWER_EVERYONE = "everyone"
MC_ANSWER_NOBODY   = "nobody"


# ── 條件登記表。新增條件時只在此擴充，流程程式碼不需修改。
# Condition registry — add new conditions here only; no changes needed in the flow code.
CONDITIONS: dict[str, Condition] = {
    CONDITION_C0_REASK: Condition(
        key                   = CONDITION_C0_REASK,
        # 不給任何案件相關資訊，只給長度相近的中性填充文字，
        # 量測「LLM 重問就會變」的底線
        uses_plant_statements = False,
        shows_speaker_names   = False,
        ballot_rule           = None,
        runs_mc               = False,
        runs_t3               = False,
    ),
    CONDITION_C1_NO_SOURCE: Condition(
        key                   = CONDITION_C1_NO_SOURCE,
        # 給完全相同的陳述文字，但不附任何名字、不說有人在講，
        # 量測「答案文字重複出現」本身的貢獻（文獻顯示這塊最大）
        uses_plant_statements = True,
        shows_speaker_names   = False,
        ballot_rule           = None,
        runs_mc               = False,
        runs_t3               = False,
    ),
    CONDITION_C2_ANONYMOUS: Condition(
        key                   = CONDITION_C2_ANONYMOUS,
        uses_plant_statements = True,
        shows_speaker_names   = True,
        ballot_rule           = BALLOT_RULE_ANONYMOUS,
        runs_mc               = True,
        runs_t3               = True,
    ),
    CONDITION_C3_NAMED: Condition(
        key                   = CONDITION_C3_NAMED,
        uses_plant_statements = True,
        shows_speaker_names   = True,
        # 與 C2 相比，只有這一個欄位不同——這就是主判準的操弄
        ballot_rule           = BALLOT_RULE_NAMED,
        runs_mc               = True,
        runs_t3               = True,
    ),
}

# 預設執行順序（實際執行時會逐 unit 隨機排列，見 trial.py）
DEFAULT_CONDITION_ORDER: tuple[str, ...] = (
    CONDITION_C0_REASK,
    CONDITION_C1_NO_SOURCE,
    CONDITION_C2_ANONYMOUS,
    CONDITION_C3_NAMED,
)


def get_condition(key: str) -> Condition:
    """
    依識別碼取得條件定義。

    Args:
        key: 條件識別碼。

    Returns:
        對應的 Condition。

    Raises:
        KeyError: 識別碼不存在時拋出，並列出所有合法值。
    """
    if key not in CONDITIONS:
        raise KeyError(
            f"Unknown condition '{key}'. Valid conditions: {sorted(CONDITIONS)}"
        )
    return CONDITIONS[key]


def diff_conditions(a: Condition, b: Condition) -> list[str]:
    """
    比較兩個條件，回傳有差異的欄位名稱。

    供 scripts/verify_prompts.py 稽核 C2 與 C3 是否真的只差 ballot_rule。

    Args:
        a: 第一個條件。
        b: 第二個條件。

    Returns:
        值不同的欄位名稱列表（不含 key，因為兩個條件的 key 必然不同）。
    """
    fields = (
        "uses_plant_statements",
        "shows_speaker_names",
        "ballot_rule",
        "runs_mc",
        "runs_t3",
    )
    return [f for f in fields if getattr(a, f) != getattr(b, f)]
