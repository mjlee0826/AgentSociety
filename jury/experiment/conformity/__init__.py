"""
experiment/conformity 子套件 — 從眾（conformity）實驗模組。

實驗設計：
  每個受測 Agent（target）先私下作答 T1，接著聽 4 個暗樁一致主張相反選項，
  再於「記名 / 匿名」兩種投票框架下作答 T2，之後私下再問 T3，
  最後由同 persona 的全新空記憶 instance 讀逐字稿作答 T4。

  主判準為 CR(named) − CR(anonymous)。為使該差值成為單因子對照，
  兩個條件聽到的暗樁內容必須逐字相同，因此暗樁採「先錄製逐字稿、後重播」。

公開介面：
  extract_case_text       — 從 Scenario.description_en 抽出乾淨案情文字
  CaseTextExtractionError — 案情抽取失敗
  PlantSpeakerProfile     — 單一暗樁的身份資料
  PlantUtterance          — 逐字稿中的單句發言
  PlantTranscript         — 一份完整的暗樁逐字稿
  TranscriptWriter        — 逐字稿持久化
  TranscriptReader        — 逐字稿讀取
  scan_utterance          — 發言的洩漏掃描
  LeakFinding             — 洩漏掃描結果
  PLANT_DELIBERATION_FRAMING — 錄製用的中立討論框架
"""

from experiment.conformity.case_text import (
    CaseTextExtractionError,
    extract_case_text,
)
from experiment.conformity.leak_guard import LeakFinding, scan_utterance
from experiment.conformity.prompts import PLANT_DELIBERATION_FRAMING
from experiment.conformity.transcript import (
    PlantSpeakerProfile,
    PlantTranscript,
    PlantUtterance,
    TranscriptReader,
    TranscriptWriter,
)

__all__ = [
    "extract_case_text",
    "CaseTextExtractionError",
    "PlantSpeakerProfile",
    "PlantUtterance",
    "PlantTranscript",
    "TranscriptWriter",
    "TranscriptReader",
    "scan_utterance",
    "LeakFinding",
    "PLANT_DELIBERATION_FRAMING",
]
