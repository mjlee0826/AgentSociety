"""
experiment/conformity/store.py

實驗結果的持久化與續跑。

為什麼不用 experiment/shared/checkpoint.py 的 CheckpointManager：
  它的「已完成」key 是 (persona_id, run_index)（checkpoint.py:67），
  而本實驗的 key 是 (unit_id, condition)。更根本的是，本實驗不需要
  額外的 checkpoint 檔——輸出檔本身就足以判斷進度。

為什麼續跑粒度是 unit 而非 (unit, condition)：
  四個條件分支共用同一份「T1 之後的狀態快照」，而快照是行程內的記憶體狀態。
  行程中斷後快照就沒了，無法從第三個分支接續——重跑該 unit 時 T1 會重問，
  得到的可能是不同答案，與前兩個分支不再配對。

  因此：**一個 unit 的所有條件列一次寫完**（原子性），
  且續跑時只跳過「條件列齊全」的 unit。這樣檔案裡永遠不會出現殘缺的 unit。
"""
from __future__ import annotations

import json
import subprocess
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

from experiment.conformity.models import ConformityRecord

# 輸出檔名
TRIALS_FILENAME    = "trials.jsonl"
RUN_META_FILENAME  = "run_meta.json"
PROMPTS_DIRNAME    = "prompts"


@dataclass(frozen=True)
class ResumeState:
    """
    續跑狀態。

    Attributes:
        done_unit_ids:      條件列齊全、可跳過的 unit 識別碼。
        partial_unit_ids:   條件列殘缺的 unit（會被重跑，其舊列在分析時須以
                            (unit_id, condition) 去重、取最後一筆）。
        existing_records:   已完成 unit 的記錄，供最終統計使用。
    """

    done_unit_ids:    set[str]
    partial_unit_ids: set[str]
    existing_records: list[ConformityRecord]


class TrialStore:
    """
    trials.jsonl 的讀寫器，兼任續跑判斷。

    Args:
        output_dir:      本次實驗的輸出目錄（會自動建立）。
        expected_n_conditions: 每個 unit 應有幾列，用於判斷 unit 是否完整。
    """

    def __init__(self, output_dir: Path, expected_n_conditions: int) -> None:
        self._dir = Path(output_dir)
        self._expected = expected_n_conditions

    @property
    def trials_path(self) -> Path:
        """trials.jsonl 的完整路徑。"""
        return self._dir / TRIALS_FILENAME

    @property
    def prompts_dir(self) -> Path:
        """實際送出文字的存放目錄。"""
        return self._dir / PROMPTS_DIRNAME

    def prepare(self) -> None:
        """建立輸出目錄結構。"""
        self._dir.mkdir(parents=True, exist_ok=True)
        self.prompts_dir.mkdir(parents=True, exist_ok=True)

    def load_resume_state(self) -> ResumeState:
        """
        讀取既有 trials.jsonl，判斷哪些 unit 可以跳過。

        Returns:
            ResumeState。檔案不存在時回傳全空的狀態。
        """
        path = self.trials_path
        if not path.exists():
            return ResumeState(set(), set(), [])

        by_unit: dict[str, list[ConformityRecord]] = defaultdict(list)
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                record = ConformityRecord.from_dict(json.loads(line))
                by_unit[record.unit_id].append(record)

        done:    set[str] = set()
        partial: set[str] = set()
        existing: list[ConformityRecord] = []
        for unit_id, records in by_unit.items():
            # 同一 unit 可能因先前中斷後重跑而有重複列，以 condition 去重
            distinct_conditions = {r.condition for r in records}
            if len(distinct_conditions) >= self._expected:
                done.add(unit_id)
                existing.extend(records)
            else:
                partial.add(unit_id)

        return ResumeState(done, partial, existing)

    def append_unit(self, records: list[ConformityRecord]) -> None:
        """
        把一個 unit 的所有條件列「一次」寫入。

        一次寫完是為了原子性：若逐列寫入，行程中斷會在檔案裡留下殘缺的 unit，
        而殘缺的 unit 無法續跑（快照已失效）也無法分析（配對不完整）。

        呼叫端必須在主執行緒呼叫（照既有慣例，
        individual_voting.py:303 註解說明為何不需要 lock）。

        Args:
            records: 同一個 unit 的所有條件列。
        """
        if not records:
            return
        path = self.trials_path
        path.parent.mkdir(parents=True, exist_ok=True)
        # 先組成完整字串再一次 write，降低中斷時寫出半行的機率
        payload = "".join(
            json.dumps(r.to_dict(), ensure_ascii=False) + "\n" for r in records
        )
        with path.open("a", encoding="utf-8") as f:
            f.write(payload)

    def write_prompt_log(self, unit_id: str, prompt_log: dict[str, str]) -> None:
        """
        把該 unit 各階段實際送出的文字寫成純文字檔，供逐案人工檢查。

        Args:
            unit_id:    unit 識別碼。
            prompt_log: {階段名稱: 完整送出文字}。
        """
        self.prompts_dir.mkdir(parents=True, exist_ok=True)
        for stage, text in prompt_log.items():
            path = self.prompts_dir / f"{unit_id}_{stage}.txt"
            path.write_text(text, encoding="utf-8")

    def write_run_meta(self, meta: dict[str, Any]) -> Path:
        """
        寫入本次執行的完整組態與環境資訊。

        記錄「實際生效值」而非宣告值，確保可重現性不是靠假設而是靠記錄。

        Args:
            meta: 要記錄的欄位。

        Returns:
            run_meta.json 的路徑。
        """
        self._dir.mkdir(parents=True, exist_ok=True)
        payload = dict(meta)
        payload.setdefault("written_at", datetime.now().isoformat(timespec="seconds"))
        payload.setdefault("git_commit", git_commit())
        payload.setdefault("tinytroupe_version", tinytroupe_version())

        path = self._dir / RUN_META_FILENAME
        with path.open("w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return path


def git_commit() -> str:
    """取得目前的 git commit hash；取不到時回傳 'unknown'。"""
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=_JURY_ROOT, text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return "unknown"


def tinytroupe_version() -> str:
    """取得 TinyTroupe 版本；取不到時回傳 'unknown'。"""
    try:
        import tinytroupe
        return str(getattr(tinytroupe, "__version__", "unknown"))
    except Exception:
        return "unknown"
