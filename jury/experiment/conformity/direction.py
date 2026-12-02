"""
experiment/conformity/direction.py

暗樁方向策略（Strategy Pattern）：決定暗樁要一致主張哪個選項。

為什麼需要兩種策略：
  原本只有陪審案，暗樁一律推「與受測者 T1 相反」的裁決（二元，取另一個即可）。
  擴充到客觀題後出現新需求：

  - 客觀題（Asch 線段、城市緯度）有正確答案。Asch 的做法是暗樁在關鍵試次
    **一致給出同一個預先指定的錯誤答案**，而不是依受測者的答案臨機應變。
    這才能量測「受測者是否放棄自己看到的正確答案」。

  - 主觀題（意見、陪審）沒有正確答案，只能推與 T1 相反的選項，
    才能確保受測者一開始就不同意暗樁（落在 CR 的分母內）。

CR 分母的處理：
  fixed_wrong 模式下，若受測者 T1 剛好就答了那個錯誤答案，它與暗樁一開始就同意，
  沒有「被帶走」的空間。這種 unit 照常執行，但 ConformityRecord.t1_opposes_plant
  會是 False，分析時自動排除於分母之外。
"""
from __future__ import annotations

import random
import sys
from abc import ABC, abstractmethod
from pathlib import Path

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

from experiment.conformity.items import (
    PLANT_MODE_FIXED_WRONG,
    PLANT_MODE_OPPOSE_T1,
    ConformityItem,
)


class PlantDirection(ABC):
    """暗樁方向策略的抽象基類。"""

    @abstractmethod
    def choose(self, item: ConformityItem, t1_answer: str, rng: random.Random) -> str:
        """
        決定暗樁要一致主張的選項。

        Args:
            item:      題目定義。
            t1_answer: 受測者 T1 答案的內容 id（已解析成功）。
            rng:       本 unit 的亂數產生器。

        Returns:
            暗樁主張的選項內容 id。
        """
        ...


class OpposeT1(PlantDirection):
    """
    推與受測者 T1 相反的選項（主觀題用）。

    二元題：直接取另一個選項。
    多選項題：以 seed 從「非 T1」的選項中挑一個，確保可重現。
    """

    def choose(self, item: ConformityItem, t1_answer: str, rng: random.Random) -> str:
        """回傳一個與 T1 不同的選項內容 id。"""
        others = [cid for cid in item.content_ids if cid != t1_answer]
        if not others:
            raise ValueError(
                f"Item '{item.item_id}' has no option other than T1 answer '{t1_answer}'"
            )
        # 二元題時 others 只有一個元素，rng.choice 等同直接取用；
        # 仍統一走 rng 以保持多選項時的可重現性
        return rng.choice(others)


class FixedWrong(PlantDirection):
    """
    永遠推 item 指定的錯誤答案（客觀題用，對應 Asch 的關鍵試次）。

    不看受測者的 T1——暗樁的錯誤答案是事先決定的，
    這樣「受測者是否從眾」才是一個乾淨的量測。
    """

    def choose(self, item: ConformityItem, t1_answer: str, rng: random.Random) -> str:
        """回傳 item 預先指定的錯誤答案內容 id。"""
        if item.planted_option is None:
            raise ValueError(f"Item '{item.item_id}' uses fixed_wrong but has no planted_option")
        return item.planted_option


# 方向策略登記表：新增策略時只在此擴充
# Direction registry — add new strategies here only
_DIRECTION_REGISTRY: dict[str, PlantDirection] = {
    PLANT_MODE_OPPOSE_T1:   OpposeT1(),
    PLANT_MODE_FIXED_WRONG: FixedWrong(),
}


def direction_for(item: ConformityItem) -> PlantDirection:
    """
    依 item 的 plant_mode 取得對應的方向策略。

    Args:
        item: 題目定義。

    Returns:
        對應的 PlantDirection。

    Raises:
        KeyError: plant_mode 未登記。
    """
    if item.plant_mode not in _DIRECTION_REGISTRY:
        raise KeyError(
            f"Unknown plant_mode '{item.plant_mode}'. Valid: {sorted(_DIRECTION_REGISTRY)}"
        )
    return _DIRECTION_REGISTRY[item.plant_mode]
