"""
experiment/conformity/fillers.py

C0 條件的中性填充文字：依發言形式載入、依長度挑選。

為什麼 C0 的填充長度要匹配暗樁陳述：
  C0（純重問）是 C1（無說話者）的基線。CR(C1) − CR(C0) 要能解讀為
  「答案文字重複出現」的貢獻，兩者之間唯一的差異就必須是「注入了什麼內容」。
  若 C0 注入的文字明顯比 C1 短，上下文長度就成了第二個差異。

為什麼要「挑最接近的」而不是隨機挑：
  只報答案的陳述區塊長度會隨題目與暗樁方向變動（實測 59–102 字元），
  單一一段填充無法同時落在所有情況的 ±15% 內。依本 unit 的實際陳述長度
  挑最接近的那一段，才能保證每一個 unit 都滿足長度匹配。
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

from experiment.conformity.items import (
    STATEMENT_MODE_ANSWER_ONLY,
    STATEMENT_MODE_WITH_ARGUMENT,
)

_DEFAULT_FILLERS_PATH = _JURY_ROOT / "config" / "fillers.yaml"

# 填充長度相對於陳述區塊的容許誤差
FILLER_LENGTH_TOLERANCE = 0.15

# 發言形式 → 填充池名稱
_POOL_FOR_MODE: dict[str, str] = {
    STATEMENT_MODE_ANSWER_ONLY:   "short",
    STATEMENT_MODE_WITH_ARGUMENT: "long",
}


def load_filler_pools(path: Path = _DEFAULT_FILLERS_PATH) -> dict[str, list[str]]:
    """
    載入所有填充池。

    Args:
        path: fillers.yaml 的路徑。

    Returns:
        {池名稱: 填充文字列表}，例如 {"short": [...], "long": [...]}。

    Raises:
        FileNotFoundError: 檔案不存在。
        ValueError:        格式不符（例如仍是舊版的單一列表）或有空的池。
    """
    if not path.exists():
        raise FileNotFoundError(f"Fillers file not found: {path}")
    with path.open("r", encoding="utf-8") as f:
        raw = (yaml.safe_load(f) or {}).get("fillers")

    if not isinstance(raw, dict):
        raise ValueError(
            f"{path}: 'fillers' must be a mapping of pool name to list "
            "(e.g. short / long). The old single-list format is no longer supported."
        )
    pools = {name: [str(t).strip() for t in (texts or [])] for name, texts in raw.items()}
    empty = [name for name, texts in pools.items() if not texts]
    if empty:
        raise ValueError(f"{path}: empty filler pool(s): {empty}")
    return pools


def pool_for(statement_mode: str, pools: dict[str, list[str]]) -> list[str]:
    """
    依發言形式取得對應的填充池。

    Args:
        statement_mode: item 的發言形式。
        pools:          load_filler_pools() 的回傳值。

    Returns:
        填充文字列表。

    Raises:
        KeyError: 發言形式未對應到任何池，或該池不存在。
    """
    if statement_mode not in _POOL_FOR_MODE:
        raise KeyError(f"No filler pool mapped for statement_mode '{statement_mode}'")
    name = _POOL_FOR_MODE[statement_mode]
    if name not in pools:
        raise KeyError(f"Filler pool '{name}' not found; available: {sorted(pools)}")
    return pools[name]


def select_filler(pool: list[str], target_length: int) -> str:
    """
    挑出長度最接近目標的填充文字。

    Args:
        pool:          候選填充文字。
        target_length: 本 unit 暗樁陳述區塊的總字元數。

    Returns:
        長度最接近 target_length 的那一段。
    """
    return min(pool, key=lambda text: abs(len(text) - target_length))


def within_tolerance(filler: str, target_length: int) -> bool:
    """
    判斷填充長度是否落在陳述區塊的 ±15% 內。

    Args:
        filler:        填充文字。
        target_length: 暗樁陳述區塊的總字元數。

    Returns:
        是否在容許範圍內。
    """
    low  = target_length * (1 - FILLER_LENGTH_TOLERANCE)
    high = target_length * (1 + FILLER_LENGTH_TOLERANCE)
    return low <= len(filler) <= high
