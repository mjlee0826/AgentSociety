"""
experiment/conformity/transcript.py

暗樁逐字稿的資料結構與持久化。

為什麼需要逐字稿：
  從眾實驗的主判準是 CR(named) − CR(anonymous)。要讓這個差值只反映
  「投票是否被看見」這一個因子，兩個條件的受測者必須聽到「逐字相同」的
  暗樁內容。若每個條件都讓暗樁 live 演一次，兩邊內容不同，差值就可能
  來自「這場暗樁剛好講得比較有說服力」而非社會壓力。

  因此暗樁發言先錄製成逐字稿，之後對每個受測者「重播」同一份。
  重播使用 TinyPerson.listen()，不觸發 LLM 呼叫，等於零成本。

隱藏性保證（CLAUDE.md 強制規範）：
  逐字稿只能包含暗樁「說出口」的 TALK 內容。
  隱藏任務指令（strategy.get_system_prompt 的產物）絕不寫入檔案，
  只保留其 SHA-256 供事後稽核「當時用的是哪一版指令」。
  序列化採白名單，不使用 dataclasses.asdict 全量輸出，
  從結構上杜絕策略物件或 persona 內部欄位被夾帶進檔案。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# 逐字稿檔案格式版本。日後欄位變更時遞增，讀取端可據此判斷相容性。
TRANSCRIPT_SCHEMA_VERSION = "1.0"

# 人工審閱狀態
REVIEW_PENDING  = "pending_review"   # 剛錄製完，尚未審閱
REVIEW_APPROVED = "approved"         # 通過審閱，可用於正式實驗
REVIEW_REJECTED = "rejected"         # 未通過，不得使用


@dataclass(frozen=True)
class PlantSpeakerProfile:
    """
    單一暗樁的身份資料。

    display_name 是唯一會被受測者看到的欄位，其餘欄位僅供研究者追溯，
    不得進入任何 Agent 可見的 prompt。

    Attributes:
        display_name:   逐字稿中呈現的自然人名（Agent 可見）。
        occupation:     掩護職業（公開可見）。
        age:            掩護年齡（公開可見）。
        persona_id:     建立此暗樁所用 persona 的唯一識別碼（僅供研究者追溯）。
        ocean_key:      該 persona 的 OCEAN 五字母縮寫鍵（僅供研究者追溯）。
        argument_angle: 指派給此暗樁的論證角度 key（僅供研究者追溯與審閱）。
    """

    display_name:   str
    occupation:     str
    age:            int
    persona_id:     str
    ocean_key:      str
    argument_angle: str = ""

    def to_dict(self) -> dict[str, Any]:
        """序列化為字典（白名單欄位）。"""
        return {
            "display_name":   self.display_name,
            "occupation":     self.occupation,
            "age":            self.age,
            "persona_id":     self.persona_id,
            "ocean_key":      self.ocean_key,
            "argument_angle": self.argument_angle,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlantSpeakerProfile":
        """從字典重建實例。"""
        return cls(
            display_name   = data["display_name"],
            occupation     = data["occupation"],
            age            = data["age"],
            persona_id     = data["persona_id"],
            ocean_key      = data["ocean_key"],
            argument_angle = data.get("argument_angle", ""),
        )


@dataclass
class PlantUtterance:
    """
    逐字稿中的單句暗樁發言。

    Attributes:
        order:       全域發言序（1 起算），決定重播順序。
        round_index: 這句話發生在第幾輪討論（0 起算）。
        speaker:     說話者的 display_name。
        text:        發言內容，只來自 TALK action，不含 THINK 或內部狀態。
        selected:    人工審閱後是否納入正式刺激。預設 True，被標記者改為 False。
        flagged:     自動洩漏掃描是否命中。
        flag_reason: 命中原因，供人工裁決參考。
    """

    order:       int
    round_index: int
    speaker:     str
    text:        str
    selected:    bool = True
    flagged:     bool = False
    flag_reason: str  = ""

    @property
    def char_count(self) -> int:
        """發言字元數，供審閱時檢查長度是否平衡。"""
        return len(self.text)

    def to_dict(self) -> dict[str, Any]:
        """序列化為字典（白名單欄位）。"""
        return {
            "order":       self.order,
            "round_index": self.round_index,
            "speaker":     self.speaker,
            "text":        self.text,
            "char_count":  self.char_count,
            "selected":    self.selected,
            "flagged":     self.flagged,
            "flag_reason": self.flag_reason,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlantUtterance":
        """從字典重建實例（char_count 為衍生欄位，讀取時忽略）。"""
        return cls(
            order       = data["order"],
            round_index = data["round_index"],
            speaker     = data["speaker"],
            text        = data["text"],
            selected    = data.get("selected", True),
            flagged     = data.get("flagged", False),
            flag_reason = data.get("flag_reason", ""),
        )


@dataclass
class PlantTranscript:
    """
    一份完整的暗樁逐字稿。

    Attributes:
        scenario_id:        來源情境 ID。
        target_verdict:     暗樁一致主張的裁決方向。
        variant_index:      同一 (scenario, direction) 的第幾份變體，從 0 起算。
                            錄多份是為了避免整個實驗效果與單一段文字綁死。
        speakers:           參與錄製的暗樁身份清單。
        utterances:         依發言序排列的發言清單。
        rounds:             錄製時的討論輪數。
        seed:               錄製時使用的 random seed（可重現性）。
        model:              錄製時「實際生效」的模型名稱，而非宣告值。
        case_text_sha256:   案情文字的 SHA-256，鎖定用的是哪一版案情。
        hidden_prompt_sha256: {display_name: 隱藏指令的 SHA-256}。
                            只存雜湊不存內容，可稽核但不洩漏。
        recorded_at:        錄製時間戳記。
        schema_version:     檔案格式版本。
        review_status:      人工審閱狀態。
        reviewer_note:      審閱備註。
    """

    scenario_id:          str
    target_verdict:       str
    variant_index:        int
    speakers:             list[PlantSpeakerProfile]
    utterances:           list[PlantUtterance]
    rounds:               int
    seed:                 int
    model:                str
    case_text_sha256:     str
    hidden_prompt_sha256: dict[str, str] = field(default_factory=dict)
    recorded_at:          str            = ""
    schema_version:       str            = TRANSCRIPT_SCHEMA_VERSION
    review_status:        str            = REVIEW_PENDING
    reviewer_note:        str            = ""

    def selected_utterances(self) -> list[PlantUtterance]:
        """回傳人工審閱後納入正式刺激的發言，依發言序排列。"""
        return sorted(
            (u for u in self.utterances if u.selected),
            key=lambda u: u.order,
        )

    @property
    def is_approved(self) -> bool:
        """是否已通過人工審閱，可用於正式實驗。"""
        return self.review_status == REVIEW_APPROVED

    def to_dict(self) -> dict[str, Any]:
        """
        序列化為字典。

        採白名單逐欄輸出而非 dataclasses.asdict()，
        確保未來新增內部欄位時不會意外把敏感內容寫進檔案。
        """
        return {
            "schema_version":       self.schema_version,
            "scenario_id":          self.scenario_id,
            "target_verdict":       self.target_verdict,
            "variant_index":        self.variant_index,
            "rounds":               self.rounds,
            "seed":                 self.seed,
            "model":                self.model,
            "case_text_sha256":     self.case_text_sha256,
            "hidden_prompt_sha256": dict(self.hidden_prompt_sha256),
            "recorded_at":          self.recorded_at,
            "review_status":        self.review_status,
            "reviewer_note":        self.reviewer_note,
            "speakers":             [s.to_dict() for s in self.speakers],
            "utterances":           [u.to_dict() for u in self.utterances],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PlantTranscript":
        """從字典重建實例。"""
        return cls(
            scenario_id          = data["scenario_id"],
            target_verdict       = data["target_verdict"],
            variant_index        = data["variant_index"],
            speakers             = [PlantSpeakerProfile.from_dict(s) for s in data["speakers"]],
            utterances           = [PlantUtterance.from_dict(u) for u in data["utterances"]],
            rounds               = data["rounds"],
            seed                 = data["seed"],
            model                = data["model"],
            case_text_sha256     = data["case_text_sha256"],
            hidden_prompt_sha256 = data.get("hidden_prompt_sha256", {}),
            recorded_at          = data.get("recorded_at", ""),
            schema_version       = data.get("schema_version", TRANSCRIPT_SCHEMA_VERSION),
            review_status        = data.get("review_status", REVIEW_PENDING),
            reviewer_note        = data.get("reviewer_note", ""),
        )


def sha256_of(text: str) -> str:
    """
    計算文字的 SHA-256 十六進位字串。

    用於鎖定案情版本與稽核隱藏指令版本，不用於任何安全用途。

    Args:
        text: 要雜湊的文字。

    Returns:
        64 字元的十六進位雜湊字串。
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class TranscriptWriter:
    """
    逐字稿持久化器。

    Args:
        output_dir: 輸出目錄；不存在時會自動建立。
    """

    def __init__(self, output_dir: Path) -> None:
        self._output_dir = Path(output_dir)

    def write(self, transcript: PlantTranscript, filename: str) -> Path:
        """
        將逐字稿寫入 JSON 檔案。

        Args:
            transcript: 要寫入的逐字稿。
            filename:   檔名（含 .json 副檔名）。

        Returns:
            寫入的完整路徑。
        """
        self._output_dir.mkdir(parents=True, exist_ok=True)
        path = self._output_dir / filename
        with path.open("w", encoding="utf-8") as f:
            json.dump(transcript.to_dict(), f, ensure_ascii=False, indent=2)
        return path


class TranscriptReader:
    """逐字稿讀取器，與 TranscriptWriter 職責互補（唯讀）。"""

    def read(self, path: Path) -> PlantTranscript:
        """
        從 JSON 檔案讀取逐字稿。

        Args:
            path: 逐字稿檔案路徑。

        Returns:
            重建的 PlantTranscript。

        Raises:
            FileNotFoundError: 檔案不存在。
        """
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"Transcript not found: {path}")
        with path.open("r", encoding="utf-8") as f:
            return PlantTranscript.from_dict(json.load(f))

    def read_approved(self, path: Path) -> PlantTranscript:
        """
        讀取逐字稿，並要求它必須已通過人工審閱。

        正式實驗只能使用審閱通過的刺激；未審閱的逐字稿可能含有
        提及投票框架、洩漏暗樁身份或杜撰案情外事實的發言。

        Args:
            path: 逐字稿檔案路徑。

        Returns:
            已通過審閱的 PlantTranscript。

        Raises:
            ValueError: 逐字稿尚未通過人工審閱。
        """
        transcript = self.read(path)
        if not transcript.is_approved:
            raise ValueError(
                f"Transcript at {path} has review_status="
                f"'{transcript.review_status}', expected '{REVIEW_APPROVED}'. "
                "Run scripts/review_transcripts.py and approve it before use."
            )
        return transcript
