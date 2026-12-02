"""
agents/registry.py

TinyPerson 全域註冊表的作用域管理（Scope Guard / RAII Pattern）。

為什麼需要這個模組：
  TinyPerson 在 _post_init 會自動把自己加進 class 層級的全域字典
  TinyPerson.all_agents（tiny_person.py:286,295），而 add_agent 遇到
  重複名稱會直接 raise ValueError（tiny_person.py:2339）。

  這對「逐 unit 反覆建立 agent」的實驗流程是致命的：
    - 若名稱固定，第二個 unit 建立同名 agent 時會炸掉
    - 若不清理，跑 150 個 unit 會在註冊表累積數百個 agent

  TinyTroupe 只提供 clear_agents()（tiny_person.py:2379），它會清空
  「全部」agent。在並行執行時，A 執行緒的 clear_agents() 會把 B 執行緒
  正在使用的 agent 一併清掉，造成難以追查的錯誤。
  TinyTroupe 沒有提供「移除單一 agent」的 API。

設計原則：
  本模組提供 scoped_agents() context manager，離開作用域時只移除
  「自己註冊的那幾個名稱」，絕不觸碰其他執行緒的 agent。
  搭配帶 unit id 的唯一名稱（例如 "T_u00042"），即可安全並行。

使用方式：
    with scoped_agents("T_u00042", "OBS_u00042"):
        target = TinyPerson(name="T_u00042")
        ...
    # 離開後 all_agents 不再含這兩個名稱，同名可重新建立
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from tinytroupe.agent import TinyPerson


def release_agent(name: str) -> bool:
    """
    從 TinyPerson 全域註冊表移除單一 agent。

    不使用 TinyPerson.clear_agents()——它會清空全部 agent，
    在並行執行時會誤清其他執行緒的 agent。

    Args:
        name: 要移除的 agent 名稱。

    Returns:
        True 表示該名稱原本存在並已移除；False 表示原本就不存在。
    """
    # dict.pop 在 CPython 的 GIL 下為原子操作，多執行緒呼叫安全
    return TinyPerson.all_agents.pop(name, None) is not None


def is_registered(name: str) -> bool:
    """
    檢查名稱是否已存在於全域註冊表。

    Args:
        name: 要檢查的 agent 名稱。

    Returns:
        名稱已被佔用則為 True。
    """
    return TinyPerson.has_agent(name)


@contextmanager
def scoped_agents(*names: str) -> Iterator[None]:
    """
    以作用域管理一組 agent 名稱，離開時自動從全域註冊表移除。

    即使區塊內拋出例外也會清理（finally），確保下一個 unit 能重用同名。
    只移除傳入的名稱，不影響其他並行執行中的 agent。

    Args:
        *names: 本作用域內會建立的 agent 名稱。

    Yields:
        None。

    Raises:
        ValueError: 若任一名稱在進入作用域前就已被佔用（代表名稱產生規則
                    有誤或上一個 unit 未正確清理），提前失敗而非讓
                    TinyPerson 在建立時才拋出難以定位的錯誤。
    """
    # 進入前先檢查名稱衝突：失敗要快，且錯誤訊息要指出是哪個名稱
    occupied = [n for n in names if TinyPerson.has_agent(n)]
    if occupied:
        raise ValueError(
            f"Agent name(s) already registered before entering scope: {occupied}. "
            "Ensure unit-scoped unique names and that the previous scope exited cleanly."
        )

    try:
        yield
    finally:
        # 無論成功或例外都要清理，否則同名重建會 raise
        for name in names:
            release_agent(name)
