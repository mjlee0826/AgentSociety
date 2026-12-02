"""
experiment/conformity/state.py

受測 Agent 的狀態快照與還原（配對設計的核心機制）。

為什麼需要快照：
  本實驗採配對設計——同一個 target 在四個條件下各答一次，四條分支共用
  同一個 T1。這樣 CR(C3) − CR(C2) 就消除了個體差異：有些 persona 天生
  容易動搖，非配對設計會把這些變異全部丟進誤差項。

  實作方式是「依序 restore」而非「同時存在多個副本」：
  存一次快照 S，每條分支開始前 restore(S)，跑完記錄結果，再 restore(S)
  跑下一條。這樣全程只有一個 TinyPerson 實例，不會撞上 TinyPerson 的
  全域名稱註冊表（add_agent 遇重名直接 raise，tiny_person.py:2339）。

已實測驗證（tiny_person.py:2264 encode / :2289 decode）：
  - 記憶乾淨回滾：branch A 新增的記憶不會出現在 branch B
  - T1 記憶保留：快照後的還原仍帶著 T1 的問答（自我承諾效果得以保留）
  - 名稱不變：decode_complete_state 還原到 self，不會產生新的註冊項

⚠ 已知的上游缺陷（tiny_person.py:2303）：
  decode_complete_state 還原 _mental_faculties 的迴圈把 faculty.from_json()
  的結果指派給區域變數，沒有寫回 list——**mental faculty 的狀態不會被還原**。
  本實驗的 target 不使用任何 mental faculty，所以不受影響；
  但未來若為 target 加上 faculty，分支之間會靜默互相污染。
"""
from __future__ import annotations

from typing import Any


class TargetSnapshot:
    """
    T1 之後的狀態快照管理器。

    刻意做成一個明確命名的小類別而非兩行 inline 呼叫，
    因為這是配對設計的成敗關鍵，值得有一個能被搜尋、能掛 docstring
    與警告的位置。

    使用方式：
        snap = TargetSnapshot()
        state = snap.capture(target)      # T1 之後
        for condition in conditions:
            snap.restore(target, state)   # 每條分支開始前
            ...
    """

    def capture(self, agent) -> dict[str, Any]:
        """
        擷取 Agent 的完整狀態。

        Args:
            agent: 已完成 T1 的 TinyPerson。

        Returns:
            可傳給 restore() 的狀態字典（已深拷貝，後續操作不會影響它）。
        """
        # encode_complete_state 內部已做 copy.deepcopy，回傳值與 agent 脫鉤
        return agent.encode_complete_state()

    def restore(self, agent, snapshot: dict[str, Any]) -> None:
        """
        把 Agent 還原到快照時的狀態。

        Args:
            agent:    要還原的 TinyPerson（必須是當初 capture 的同一個實例）。
            snapshot: capture() 的回傳值。

        Raises:
            ValueError: 快照不屬於這個 agent（名稱不符）時拋出。
                        傳錯 agent 會造成靜默的資料污染，必須提前失敗。
        """
        snapshot_name = snapshot.get("name")
        if snapshot_name is not None and snapshot_name != agent.name:
            raise ValueError(
                f"Snapshot belongs to agent '{snapshot_name}' but was applied to "
                f"'{agent.name}'. Restoring across agents would silently corrupt the "
                "paired design."
            )
        # decode_complete_state 內部也會 deepcopy，因此同一份快照可重複使用
        agent.decode_complete_state(snapshot)
