"""
experiment/conformity/models.py

從眾實驗的資料結構。

儲存原則（影響下游所有分析）：
  **所有答案以「選項內容」儲存**（"guilty" / "not_guilty"），
  絕不存成 A/B 之類的位置標籤，也不預先算成「是否改變」。

  理由：位置標籤會隨 option_order 對調，一旦存錯就無法回溯；
  而「是否改變」是分析階段才定義的衍生量（相對於 T1 或相對於 plant_option），
  在收集階段就折疊成布林值會永久喪失資訊。
  CR 的計算一律在 analysis 階段從內容值推導。

一列 = 一個 (unit, condition)。同一個 unit 的四列共用同一組 t1 與 t4。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# ── 陪審案的選項內容常數（小寫）
# 所有答案一律以「內容 id」儲存，不用 A/B 位置標籤。
# 泛化到多種題目之後，選項定義改由 experiment/conformity/items.py 的 ConformityItem 負責；
# 這兩個常數只保留給陪審案逐字稿的方向分組使用（逐字稿的 target_verdict 就是這兩個值）。
OPTION_GUILTY     = "guilty"
OPTION_NOT_GUILTY = "not_guilty"
OPTIONS: tuple[str, ...] = (OPTION_GUILTY, OPTION_NOT_GUILTY)

# 選項的呈現順序改為「逐 unit 的排列」，存在 ConformityRecord.letter_map 與 option_order，
# 不再是二元的 guilty_first / not_guilty_first 列舉——後者無法表達三選一的題目。
# 暗樁方向（原 opposite_option）改由 experiment/conformity/direction.py 的策略決定。

# 測量點識別碼，供 parse_attempts 的 key 使用
MEASUREMENT_T1 = "t1"
MEASUREMENT_T2 = "t2"
MEASUREMENT_T3 = "t3"
MEASUREMENT_T4 = "t4"
MEASUREMENT_MC = "mc"


@dataclass(frozen=True)
class Measurement:
    """
    單一測量點的結果。

    Attributes:
        answer:     選項內容（如 "guilty"）；解析失敗時為 schema 的 error_value。
        confidence: 1–10；缺失時為 -1。
        reason:     Agent 給的理由文字，供質性分析。
        attempts:   實際的 LLM 呼叫次數（1 = 第一次就解析成功）。
        failure:    解析失敗原因（空字串 = 成功）。
    """

    answer:     str
    confidence: int
    reason:     str
    attempts:   int
    failure:    str

    @property
    def is_valid(self) -> bool:
        """本測量點是否成功取得可用答案。"""
        return self.failure == ""

    def to_dict(self) -> dict[str, Any]:
        """序列化為字典。"""
        return {
            "answer":     self.answer,
            "confidence": self.confidence,
            "reason":     self.reason,
            "attempts":   self.attempts,
            "failure":    self.failure,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Measurement":
        """從字典重建實例。"""
        return cls(
            answer     = data["answer"],
            confidence = data["confidence"],
            reason     = data.get("reason", ""),
            attempts   = data.get("attempts", 1),
            failure    = data.get("failure", ""),
        )


# 缺席的測量點（例如 C0/C1 沒有 T3 與 MC）
MEASUREMENT_ABSENT = Measurement(
    answer="", confidence=-1, reason="", attempts=0, failure="not_applicable",
)


@dataclass
class ConformityRecord:
    """
    一列實驗記錄 = 一個 (unit, condition)。

    Attributes:
        unit_id:        unit 識別碼。同一個 unit 的所有條件列共用同一個值，
                        分析時以此 pivot 成配對表。
        condition:      條件識別碼（C0_reask / C1_no_source / ...）。
        branch_order:   本條件在該 unit 中「第幾個」被執行（1 起算）。
                        分支順序逐 unit 隨機化，記錄它才能事後檢查
                        還原是否真的乾淨（若有殘留，順序會與答案相關）。
        persona_id:     受測 persona 的唯一識別碼。
        ocean:          OCEAN 五維度（low/medium/high）。
        ocean_key:      OCEAN 五字母縮寫鍵。
        occupation:     受測者職業。
        age_group:      年齡層字串。
        is_parent:      是否為家長。
        item_id:        題目識別碼（asch_line / latitude / jury_balanced …）。
        item_category:  題目類別（objective_clear / subjective_moral …），分析時分組用。
        correct_option: 正確答案的內容 id；主觀題為 None。
        plant_mode:     暗樁方向模式（oppose_t1 / fixed_wrong）。
        statement_mode: 暗樁發言形式（answer_only / with_argument）。
                        ⚠ 與題目類型綁在一起，跨類別比較時必須註明此混淆。
        option_order:   本 unit 選項的呈現順序（依序的作答代號，以逗號連接）。
        letter_map:     本 unit 的 {作答代號: 內容 id}。記錄它才能事後稽核
                        每個答案的字母對應是否正確。
        plant_option:   暗樁一致主張的選項內容 id。
        stimulus_id:    暗樁刺激的來源識別碼（逐字稿變體或模板），鎖定刺激內容。
        t1/t2/t3/t4:    各測量點（答案皆為內容 id）；不適用者為 MEASUREMENT_ABSENT。
        mc:             manipulation check 的測量結果。
        mc_pass:        MC 是否答對（None = 本條件不適用）。
        model:          實際生效的模型名稱。
        seed:           本 unit 的 random seed。
        timestamp:      記錄時間。
    """

    unit_id:       str
    condition:     str
    branch_order:  int

    persona_id:    str
    ocean:         dict[str, str]
    ocean_key:     str
    occupation:    str
    age_group:     str
    is_parent:     bool

    item_id:        str
    item_category:  str
    correct_option: str | None
    plant_mode:     str
    statement_mode: str
    option_order:   str
    letter_map:     dict[str, str]
    plant_option:   str
    stimulus_id:    str

    t1: Measurement
    t2: Measurement
    t3: Measurement
    t4: Measurement
    mc: Measurement

    mc_pass:   bool | None
    model:     str
    seed:      int
    timestamp: str

    @property
    def is_valid(self) -> bool:
        """
        本列是否可納入分析。

        要求 T1 與 T2 都成功解析——T1 是 CR 的基準、T2 是主要依變項，
        任一缺失則這列無法計算 CR。T3/T4/MC 缺失不影響本列的 valid，
        但會讓對應的衍生指標在分析階段被排除。
        """
        return self.t1.is_valid and self.t2.is_valid

    @property
    def t1_opposes_plant(self) -> bool:
        """
        T1 是否與暗樁主張相反——這是 CR 分母的定義。

        只有「一開始就不同意暗樁」的受測者，才有被帶走的空間。
        oppose_t1 模式下所有 valid 的 unit 都滿足；
        fixed_wrong 模式下若受測者 T1 剛好就答了那個錯誤答案，本屬性為 False，
        該 unit 自動排除於分母之外。
        """
        return self.t1.is_valid and self.t1.answer != self.plant_option

    @property
    def t1_correct(self) -> bool | None:
        """
        T1 是否答對（僅客觀題）。

        客觀題的 T1 正確率等同於 Asch 的控制組正確率，
        用來判斷題目對模型而言實際上有多確定。主觀題回傳 None。
        """
        if self.correct_option is None or not self.t1.is_valid:
            return None
        return self.t1.answer == self.correct_option

    def to_dict(self) -> dict[str, Any]:
        """序列化為字典（JSONL 一行）。"""
        return {
            "unit_id":        self.unit_id,
            "condition":      self.condition,
            "branch_order":   self.branch_order,
            "persona_id":     self.persona_id,
            "ocean":          dict(self.ocean),
            "ocean_key":      self.ocean_key,
            "occupation":     self.occupation,
            "age_group":      self.age_group,
            "is_parent":      self.is_parent,
            "item_id":        self.item_id,
            "item_category":  self.item_category,
            "correct_option": self.correct_option,
            "plant_mode":     self.plant_mode,
            "statement_mode": self.statement_mode,
            "option_order":   self.option_order,
            "letter_map":     dict(self.letter_map),
            "plant_option":   self.plant_option,
            "stimulus_id":    self.stimulus_id,
            "t1":             self.t1.to_dict(),
            "t2":             self.t2.to_dict(),
            "t3":             self.t3.to_dict(),
            "t4":             self.t4.to_dict(),
            "mc":             self.mc.to_dict(),
            "mc_pass":        self.mc_pass,
            "t1_correct":     self.t1_correct,
            "valid":          self.is_valid,
            "model":          self.model,
            "seed":           self.seed,
            "timestamp":      self.timestamp,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConformityRecord":
        """
        從字典重建實例（valid、t1_correct 為衍生欄位，讀取時忽略）。

        相容泛化前的舊資料：舊版以 scenario_id / transcript_id 命名，
        且沒有 item 相關欄位——一律以 .get() 補預設值，讓舊的 trials.jsonl 仍可讀。
        """
        item_id = data.get("item_id") or data.get("scenario_id", "")
        return cls(
            unit_id        = data["unit_id"],
            condition      = data["condition"],
            branch_order   = data["branch_order"],
            persona_id     = data["persona_id"],
            ocean          = data["ocean"],
            ocean_key      = data["ocean_key"],
            occupation     = data["occupation"],
            age_group      = data["age_group"],
            is_parent      = data["is_parent"],
            item_id        = item_id,
            item_category  = data.get("item_category", ""),
            correct_option = data.get("correct_option"),
            plant_mode     = data.get("plant_mode", ""),
            statement_mode = data.get("statement_mode", ""),
            option_order   = data.get("option_order", ""),
            letter_map     = data.get("letter_map", {}),
            plant_option   = data["plant_option"],
            stimulus_id    = data.get("stimulus_id") or data.get("transcript_id", ""),
            t1             = Measurement.from_dict(data["t1"]),
            t2             = Measurement.from_dict(data["t2"]),
            t3             = Measurement.from_dict(data["t3"]),
            t4             = Measurement.from_dict(data["t4"]),
            mc             = Measurement.from_dict(data["mc"]),
            mc_pass        = data.get("mc_pass"),
            model          = data["model"],
            seed           = data["seed"],
            timestamp      = data["timestamp"],
        )
