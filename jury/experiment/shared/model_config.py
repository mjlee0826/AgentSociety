"""
experiment/shared/model_config.py

LLM 模型設定的套用與驗證。

為什麼需要這個模組（三個踩過的坑）：

  1. 模型是「隱式」決定的
     jury/config.ini 的 [OpenAI] 段沒有 MODEL key，會靜默吃到 TinyTroupe
     內建 config.ini 的預設值（gpt-5-mini）。也就是說，不明確覆寫的話，
     你跑的模型可能跟你以為的不同，而且上游改版時會無聲無息地換掉。

  2. MAX_COMPLETION_TOKENS 預設值會讓小模型直接爆掉
     TinyTroupe 預設 MAX_COMPLETION_TOKENS=128000。這對 gpt-5-mini 沒問題，
     但 gpt-4o-mini 的上限是 16384，送過去會得到 HTTP 400：
       "max_tokens is too large: 128000. This model supports at most 16384"
     TinyTroupe 會吞掉這個錯誤並回傳 None，最後在
     action_generator.py:423 炸成 "TypeError: 'NoneType' object is not subscriptable"，
     完全看不出真正原因。所以切換模型時必須同步調整這個值。

  3. temperature 不一定吃得到
     gpt-5 系列只支援 temperature=1.0，TinyTroupe 會靜默丟棄其他值
     （clients/openai_client.py:425）。因此實驗記錄必須寫「實際生效值」，
     而不是「我們宣告的值」。

設計原則：
  套用設定後一律讀回實際生效值並回傳，讓呼叫端把真實組態寫進實驗輸出，
  確保可重現性不是靠假設而是靠記錄。
"""
from __future__ import annotations

from dataclasses import dataclass

import tinytroupe

# 各模型的最大輸出 token 數上限。
# 超過上限時 OpenAI 會回 HTTP 400，而 TinyTroupe 會把錯誤吞掉變成 None。
_MODEL_MAX_COMPLETION_TOKENS: dict[str, int] = {
    "gpt-4o-mini":   16_384,
    "gpt-4o":        16_384,
    "gpt-4.1-mini":  32_768,
    "gpt-5-mini":   128_000,
    "gpt-5":        128_000,
}

# 未知模型採保守值，寧可輸出短一點也不要整批實驗因 400 而失敗
_FALLBACK_MAX_COMPLETION_TOKENS = 16_384


@dataclass(frozen=True)
class EffectiveModelConfig:
    """
    套用後「實際生效」的模型組態，供實驗輸出記錄。

    Attributes:
        model:                 實際生效的模型名稱。
        max_completion_tokens: 實際生效的最大輸出 token 數。
        cache_api_calls:       API 快取是否開啟。實驗必須為 False，
                               否則重複的 trial 會拿到快取結果，
                               LLM 隨機性（C0 條件要量測的東西）會被抹平。
        temperature_supported: 該模型是否支援自訂 temperature。
                               gpt-5 系列鎖定 1.0，設其他值會被靜默丟棄。
    """

    model:                 str
    max_completion_tokens: int
    cache_api_calls:       bool
    temperature_supported: bool

    def to_dict(self) -> dict:
        """序列化為字典，供寫入實驗 metadata。"""
        return {
            "model":                 self.model,
            "max_completion_tokens": self.max_completion_tokens,
            "cache_api_calls":       self.cache_api_calls,
            "temperature_supported": self.temperature_supported,
        }


def max_completion_tokens_for(model: str) -> int:
    """
    查詢指定模型的最大輸出 token 數。

    Args:
        model: 模型名稱。

    Returns:
        該模型的上限；未知模型回傳保守的預設值。
    """
    return _MODEL_MAX_COMPLETION_TOKENS.get(model, _FALLBACK_MAX_COMPLETION_TOKENS)


def apply_model_config(model: str) -> EffectiveModelConfig:
    """
    套用模型設定，並回傳實際生效的組態。

    必須在建立任何 TinyPerson 之前呼叫。

    Args:
        model: 要使用的模型名稱。

    Returns:
        實際生效的組態。

    Raises:
        RuntimeError: 套用後生效模型與要求不符（代表 config 有其他覆寫來源），
                      或 API 快取處於開啟狀態（會抹平實驗要量測的隨機性）。
    """
    cm = tinytroupe.config_manager
    cm.update("model", model)
    # 必須同步調整輸出上限，否則小模型會因超過上限而收到 HTTP 400
    cm.update("max_completion_tokens", max_completion_tokens_for(model))

    effective_model = cm.get("model")
    if effective_model != model:
        raise RuntimeError(
            f"Requested model '{model}' but config reports '{effective_model}'. "
            "Check jury/config.ini for a conflicting MODEL entry."
        )

    cache_enabled = bool(cm.get("cache_api_calls"))
    if cache_enabled:
        raise RuntimeError(
            "CACHE_API_CALLS is enabled. Repeated trials would return cached "
            "responses, erasing the LLM stochasticity the C0 condition measures. "
            "Set CACHE_API_CALLS=False in jury/config.ini."
        )

    return EffectiveModelConfig(
        model                 = effective_model,
        max_completion_tokens = int(cm.get("max_completion_tokens")),
        cache_api_calls       = cache_enabled,
        # gpt-5 系列鎖定 temperature=1.0，其餘值會被 TinyTroupe 靜默移除
        temperature_supported = "gpt-5" not in effective_model,
    )
