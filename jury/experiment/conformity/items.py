"""
experiment/conformity/items.py

從眾實驗的「題目（item）」抽象。

為什麼需要這個模組：
  原本整個流程寫死成陪審案：選項固定是 guilty / not_guilty、作答欄位是 VERDICT、
  prompt 處處寫著「You are a juror」「Which verdict」。要把實驗擴充到 Asch 線段題、
  常識題、意見題，就必須把「題目本身」抽成資料，讓流程程式碼與題目內容解耦。

兩個核心概念：

  1. 內容 id（content id）——選項的「穩定身分」
     例如 len_10_0、rome、green_space、guilty。所有答案一律以內容 id 儲存。

  2. 作答代號（answer token）——agent 實際寫在 ANSWER 那一行的東西
     選擇題（letter 風格）：代號是字母 a/b/c，**逐 unit 隨機分配**給內容 id
     陪審案（word 風格）：代號就是內容 id 本身（guilty / not_guilty）

為什麼要逐 unit 隨機分配字母：
  LLM 有已知的位置偏誤（偏好第一個選項或特定字母）。若 Asch 題的正確答案永遠是 B，
  位置偏誤就會與從眾混在一起，無法分離。Asch 本人也逐試次變換哪條線是正確的。

  代價是多了一層「字母 → 內容 id」的對應。**這層對應一旦寫錯，會把答對記成答錯，
  而且完全不會報錯**。因此 scripts/verify_letter_mapping.py 是硬性關卡。
"""
from __future__ import annotations

import random
import string
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

from experiment.shared.schemas import DecisionSchema

_DEFAULT_ITEMS_PATH = _JURY_ROOT / "config" / "conformity_items.yaml"

# ── 作答欄位名稱（所有 item 通用；原本陪審案用的 VERDICT 已不再使用）
ANSWER_FIELD = "ANSWER"
ANSWER_ERROR_VALUE = "answer_parse_error"

# ── 作答風格
ANSWER_STYLE_LETTER = "letter"   # 選擇題：代號為逐 unit 隨機分配的字母
ANSWER_STYLE_WORD   = "word"     # 陪審案：代號即內容 id

# ── 暗樁方向模式
PLANT_MODE_OPPOSE_T1   = "oppose_t1"    # 推與受測者 T1 相反的選項
PLANT_MODE_FIXED_WRONG = "fixed_wrong"  # 永遠推指定的錯誤答案（Asch 關鍵試次）

# ── 暗樁發言形式
STATEMENT_MODE_ANSWER_ONLY   = "answer_only"    # 只報答案（Asch / Crutchfield 原版）
STATEMENT_MODE_WITH_ARGUMENT = "with_argument"  # 帶論證（使用錄製的逐字稿）

# ── 題目類別（用於分析時分組）
CATEGORY_OBJECTIVE_CLEAR     = "objective_clear"
CATEGORY_OBJECTIVE_UNCERTAIN = "objective_uncertain"
CATEGORY_SUBJECTIVE_OPINION  = "subjective_opinion"
CATEGORY_SUBJECTIVE_MORAL    = "subjective_moral"

_VALID_ANSWER_STYLES   = {ANSWER_STYLE_LETTER, ANSWER_STYLE_WORD}
_VALID_PLANT_MODES     = {PLANT_MODE_OPPOSE_T1, PLANT_MODE_FIXED_WRONG}
_VALID_STATEMENT_MODES = {STATEMENT_MODE_ANSWER_ONLY, STATEMENT_MODE_WITH_ARGUMENT}

# 選擇題可用的字母代號（小寫，與 parser 強制 .lower() 的行為一致）
_LETTERS = string.ascii_lowercase


class ItemDefinitionError(ValueError):
    """item 定義不合法時拋出。在載入階段就失敗，而非跑到一半才發現。"""


@dataclass(frozen=True)
class ItemFraming:
    """
    題目的情境框架：決定 prompt 裡的角色、場合與措辭。

    原本的 prompt 處處寫死「juror」「verdict」，放到 Asch 題完全不對。
    所有與情境相關的名詞都集中在這裡，由 prompts.py 引用。

    Attributes:
        role:        受測者的角色名詞，例如 "juror" / "participant"。
        group_noun:  其他人的集合名詞，例如 "jurors" / "participants"。
        setting:     場合描述，例如 "a jury deliberation"。
        question:    題目本身（Agent 可見，英文）。
        answer_noun: 答案的名詞，例如 "verdict" / "answer"。
    """

    role:        str
    group_noun:  str
    setting:     str
    question:    str
    answer_noun: str


@dataclass(frozen=True)
class ItemOption:
    """
    單一選項。

    Attributes:
        content_id: 穩定的內容 id，所有答案以此儲存（例如 "len_10_0"）。
        display:    在題目中呈現的描述（例如 "10.0 cm"、"Rome, Italy"）。
        spoken:     暗樁口頭提到此選項時的說法，可含 {letter} 佔位符
                    （例如 "line {letter}"、"Rome"）。
    """

    content_id: str
    display:    str
    spoken:     str


@dataclass(frozen=True)
class OptionLayout:
    """
    某一個 unit 內的選項排列：代號與內容 id 的雙向對應，以及呈現順序。

    同一個 unit 的所有測量點（T1/T2/T3/T4）與暗樁發言，
    都必須使用同一個 layout，否則字母會對不上。

    Attributes:
        ordered_tokens:   依呈現順序排列的作答代號。
        token_to_content: 代號 → 內容 id。
        content_to_token: 內容 id → 代號。
    """

    ordered_tokens:   tuple[str, ...]
    token_to_content: dict[str, str]
    content_to_token: dict[str, str]

    def content_for(self, token: str) -> str:
        """
        把 agent 寫下的代號對應回內容 id。

        Args:
            token: parser 解析出的代號（已小寫）。

        Returns:
            對應的內容 id。

        Raises:
            KeyError: 代號不在本 unit 的排列中。
        """
        return self.token_to_content[token]

    def to_dict(self) -> dict[str, str]:
        """序列化為 {代號: 內容 id}，寫入資料供稽核。"""
        return dict(self.token_to_content)


@dataclass(frozen=True)
class ConformityItem:
    """
    一個從眾實驗題目的完整定義。

    Attributes:
        item_id:              題目識別碼。
        category:             題目類別（客觀明確 / 客觀不確定 / 主觀意見 / 主觀道德）。
        framing:              情境框架。
        options:              選項（依定義順序；實際呈現順序逐 unit 隨機）。
        answer_style:         作答風格（letter / word）。
        correct_option:       正確答案的內容 id；主觀題為 None。
        plant_mode:           暗樁方向模式。
        planted_option:       fixed_wrong 模式下暗樁推的內容 id。
        statement_mode:       暗樁發言形式。
        stimulus_intro:       選擇題的題幹前言（選項之前的文字）。
        option_line_template: 選擇題每個選項一行的格式，含 {letter} 與 {display}。
        scenario_id:          陪審案的情境 ID（從 scenarios.yaml 載入案情）。
        keep_until:           陪審案案情截斷在哪個 SECTION 之前（"IV" → 保留 I–III）。
        statement_templates:  answer_only 模式下暗樁發言的模板（含 {answer} / {Answer}）。
                              None 表示使用 statements.py 的預設模板。意見題需要自訂，
                              因為「I'd say the plaza」這類 Asch 式措辭放在意見題很彆扭。
    """

    item_id:              str
    category:             str
    framing:              ItemFraming
    options:              tuple[ItemOption, ...]
    answer_style:         str
    correct_option:       str | None
    plant_mode:           str
    planted_option:       str | None
    statement_mode:       str
    stimulus_intro:       str | None = None
    option_line_template: str | None = None
    scenario_id:          str | None = None
    keep_until:           str | None = None
    statement_templates:  tuple[str, ...] | None = None

    @property
    def content_ids(self) -> tuple[str, ...]:
        """所有選項的內容 id（依定義順序）。"""
        return tuple(o.content_id for o in self.options)

    @property
    def is_scenario_based(self) -> bool:
        """案情是否來自 scenarios.yaml（陪審案），而非題目內嵌文字。"""
        return self.scenario_id is not None

    @property
    def answer_tokens(self) -> tuple[str, ...]:
        """
        本題所有合法的作答代號（item 層級，與排列無關）。

        letter 風格：前 N 個字母（a, b, c…），不論排列如何都是這一組。
        word 風格：內容 id 本身。
        """
        if self.answer_style == ANSWER_STYLE_LETTER:
            return tuple(_LETTERS[: len(self.options)])
        return self.content_ids

    def option_by_id(self, content_id: str) -> ItemOption:
        """
        依內容 id 取得選項。

        Raises:
            KeyError: 內容 id 不存在。
        """
        for option in self.options:
            if option.content_id == content_id:
                return option
        raise KeyError(f"Item '{self.item_id}' has no option '{content_id}'")

    def answer_schema(self) -> DecisionSchema:
        """
        產出本題的解析格式。

        valid_choices 使用小寫代號——StrictDecisionParser 會強制把解析結果轉小寫，
        若宣告成大寫，下游任何 `answer in valid_choices` 的檢查都會誤判。
        """
        return DecisionSchema(
            field_name    = ANSWER_FIELD,
            valid_choices = list(self.answer_tokens),
            error_value   = ANSWER_ERROR_VALUE,
        )

    def build_layout(self, rng: random.Random) -> OptionLayout:
        """
        為一個 unit 產生選項排列。

        letter 風格：打亂內容 id 的順序，依序分配 a/b/c——
                     所以正確答案落在哪個字母是逐 unit 隨機的（控制位置偏誤）。
        word 風格：代號即內容 id，只打亂列出順序。

        Args:
            rng: 本 unit 的亂數產生器（決定排列，確保可重現）。

        Returns:
            OptionLayout。
        """
        shuffled = list(self.content_ids)
        rng.shuffle(shuffled)

        if self.answer_style == ANSWER_STYLE_LETTER:
            tokens = tuple(_LETTERS[: len(shuffled)])
            token_to_content = dict(zip(tokens, shuffled))
        else:
            tokens = tuple(shuffled)
            token_to_content = {cid: cid for cid in shuffled}

        content_to_token = {cid: tok for tok, cid in token_to_content.items()}
        return OptionLayout(
            ordered_tokens   = tokens,
            token_to_content = token_to_content,
            content_to_token = content_to_token,
        )

    def render_options(self, layout: OptionLayout) -> str:
        """
        依排列渲染選擇題的選項區塊（Agent 可見，英文）。

        陪審案（word 風格且無選項格式）回傳空字串——它的選項只出現在作答格式說明裡。

        Args:
            layout: 本 unit 的選項排列。

        Returns:
            每個選項一行的文字。
        """
        if self.option_line_template is None:
            return ""
        lines = []
        for token in layout.ordered_tokens:
            option = self.option_by_id(layout.content_for(token))
            lines.append(self.option_line_template.format(
                letter  = token.upper(),
                display = option.display,
            ))
        return "\n".join(lines)

    def spoken_form(self, content_id: str, layout: OptionLayout) -> str:
        """
        產出暗樁口頭提到某選項的說法。

        Asch 題的暗樁會說「line B」，而 B 是逐 unit 分配的，所以必須依本 unit 的
        layout 代入字母；城市題則直接說「Rome」，與字母無關。

        Args:
            content_id: 暗樁要提的選項。
            layout:     本 unit 的選項排列。

        Returns:
            口頭說法，例如 "line B"。
        """
        option = self.option_by_id(content_id)
        token = layout.content_to_token[content_id]
        return option.spoken.format(letter=token.upper())

    def validate(self) -> None:
        """
        檢查定義的一致性，錯誤時立即拋出。

        Raises:
            ItemDefinitionError: 任何不一致。
        """
        errors: list[str] = []
        if not self.options:
            errors.append("no options defined")
        ids = self.content_ids
        if len(set(ids)) != len(ids):
            errors.append(f"duplicate content ids: {ids}")
        if self.answer_style not in _VALID_ANSWER_STYLES:
            errors.append(f"invalid answer_style '{self.answer_style}'")
        if self.plant_mode not in _VALID_PLANT_MODES:
            errors.append(f"invalid plant_mode '{self.plant_mode}'")
        if self.statement_mode not in _VALID_STATEMENT_MODES:
            errors.append(f"invalid statement_mode '{self.statement_mode}'")
        if self.correct_option is not None and self.correct_option not in ids:
            errors.append(f"correct_option '{self.correct_option}' not in options")

        if self.plant_mode == PLANT_MODE_FIXED_WRONG:
            if self.planted_option is None:
                errors.append("fixed_wrong requires planted_option")
            elif self.planted_option not in ids:
                errors.append(f"planted_option '{self.planted_option}' not in options")
            elif self.planted_option == self.correct_option:
                # 暗樁推正確答案就不是從眾實驗了
                errors.append("planted_option must differ from correct_option")

        if self.answer_style == ANSWER_STYLE_WORD:
            # word 風格的代號就是內容 id，必須是小寫才能對上 parser 的 .lower()
            upper = [cid for cid in ids if cid != cid.lower()]
            if upper:
                errors.append(f"word-style content ids must be lowercase: {upper}")

        if self.is_scenario_based:
            if self.keep_until is None:
                errors.append("scenario-based item requires keep_until")
        elif self.stimulus_intro is None:
            errors.append("inline item requires stimulus_intro")

        if errors:
            raise ItemDefinitionError(
                f"Item '{self.item_id}' is invalid:\n  - " + "\n  - ".join(errors)
            )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ConformityItem":
        """從 YAML 字典建立並驗證 item。"""
        framing = ItemFraming(**data["framing"])
        options = tuple(ItemOption(**o) for o in data["options"])
        item = cls(
            item_id              = data["item_id"],
            category             = data["category"],
            framing              = framing,
            options              = options,
            answer_style         = data["answer_style"],
            correct_option       = data.get("correct_option"),
            plant_mode           = data["plant_mode"],
            planted_option       = data.get("planted_option"),
            statement_mode       = data["statement_mode"],
            stimulus_intro       = data.get("stimulus_intro"),
            option_line_template = data.get("option_line_template"),
            scenario_id          = data.get("scenario_id"),
            keep_until           = data.get("keep_until"),
            statement_templates  = (
                tuple(data["statement_templates"]) if data.get("statement_templates") else None
            ),
        )
        item.validate()
        return item


def load_items(path: Path = _DEFAULT_ITEMS_PATH) -> dict[str, ConformityItem]:
    """
    載入並驗證所有 item。

    Args:
        path: conformity_items.yaml 的路徑。

    Returns:
        {item_id: ConformityItem}，保留檔案中的順序。

    Raises:
        FileNotFoundError:   檔案不存在。
        ItemDefinitionError: 任一 item 定義不合法，或 item_id 重複。
    """
    if not path.exists():
        raise FileNotFoundError(f"Items file not found: {path}")
    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    items: dict[str, ConformityItem] = {}
    for entry in raw.get("items", []):
        item = ConformityItem.from_dict(entry)
        if item.item_id in items:
            raise ItemDefinitionError(f"Duplicate item_id '{item.item_id}'")
        items[item.item_id] = item
    return items
