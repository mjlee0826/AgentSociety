"""
experiment/conformity/trial.py

單一 unit 的完整執行流程（配對設計的核心）。

一個 unit = 一個受測 persona 在「一個題目」上跑完所有條件。流程：

    建立 target → listen(題幹) → T1（私下初答）
        ↓
    依題目的方向策略決定暗樁主張 → 依發言來源策略產出暗樁發言
        ↓
    📸 快照
        ├─ restore → C0：中性填充文字 → T2
        ├─ restore → C1：去名陳述 → T2
        ├─ restore → C2：具名陳述 + 私下作答 → T2 → T3 → MC
        └─ restore → C3：具名陳述 + 公開作答 → T2 → T3 → MC
        ↓
    T4（全新空記憶實例讀紀錄）→ 四列共用

四個關鍵設計：

  1. **target 只聽不說**。暗樁陳述一律用 listen() 注入（不觸發 LLM、零成本），
     target 只在 T1/T2/T3/MC 行動。若 target 在討論階段發言，它已經公開表態過，
     私下作答的條件就不純了——這不只是省錢，是方法論必要。

  2. **分支順序逐 unit 隨機化**。restore 已實測乾淨，但這是保險：
     若存在未測到的狀態殘留，隨機化能讓它不變成系統性偏誤。

  3. **一個 unit 只用一個選項排列**。題幹、所有測量點、暗樁發言、T4 都共用
     同一個 OptionLayout，否則題目裡的「line B」與暗樁口中的「line B」會指向不同的線。

  4. **題目本身不寫在流程裡**。題目類型、方向策略、發言來源都來自 ConformityItem，
     流程程式碼對「這是 Asch 題還是陪審案」一無所知。
"""
from __future__ import annotations

import random
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

from personas.models import PersonaProfile

from agents.factory import AgentFactory
from agents.registry import scoped_agents
from experiment.conformity.conditions import Condition, get_condition
from experiment.conformity.direction import direction_for
from experiment.conformity.fillers import select_filler
from experiment.conformity.items import ConformityItem
from experiment.conformity.models import (
    MEASUREMENT_ABSENT,
    MEASUREMENT_MC,
    MEASUREMENT_T2,
    MEASUREMENT_T3,
    ConformityRecord,
    Measurement,
)
from experiment.conformity.observer import observer_agent_name, run_observer
from experiment.conformity.parser import (
    StrictDecisionParser,
    ask_with_retry,
    to_content_measurement,
    to_measurement,
)
from experiment.conformity.prompts import (
    MESSAGE_ACT,
    RETRY_PROMPT,
    PromptContext,
    build_branch_messages,
    build_stimulus_text,
    t1_prompt,
)
from experiment.conformity.state import TargetSnapshot
from experiment.conformity.statements import StatementSource
from experiment.shared.utils import build_persona_id

# target 的 agent 名稱前綴
TARGET_NAME_PREFIX = "T_"
# option_order 欄位中作答代號的分隔符
_OPTION_ORDER_SEPARATOR = ","


def target_agent_name(unit_id: str) -> str:
    """產出 target 的 agent 名稱（供 scoped_agents 做作用域清理）。"""
    return f"{TARGET_NAME_PREFIX}{unit_id}"


@dataclass(frozen=True)
class TrialConfig:
    """
    單一 unit 執行所需的設定。

    Attributes:
        condition_keys:    要執行的條件識別碼（實際執行時會逐 unit 隨機排列）。
        max_parse_retries: 每個測量點的解析重試上限。
        model:             實際生效的模型名稱（寫入資料）。
    """

    condition_keys:    tuple[str, ...]
    max_parse_retries: int
    model:             str


@dataclass
class UnitOutcome:
    """
    一個 unit 的完整結果。

    Attributes:
        records:    每個條件一列。
        prompt_log: {階段名稱: 實際送出的完整文字}，供人工檢查。
        aborted:    True 表示 T1 解析失敗，整個 unit 作廢（records 為空）。
        abort_note: 作廢原因。
    """

    records:    list[ConformityRecord]
    prompt_log: dict[str, str]
    aborted:    bool = False
    abort_note: str  = ""


class TrialRunner:
    """
    外觀模式 (Facade) — 執行單一題目上的一個 unit。

    本類別不做任何 I/O（不讀檔、不寫檔），純粹是流程協調，
    方便被 run.py 並行呼叫，也方便在 pilot 階段單獨驅動。

    Args:
        factory:          Agent 工廠。
        item:             題目定義。
        case_text:        陪審案的案情文字；選擇題傳 None。
        statement_source: 暗樁發言來源策略（模板或錄製逐字稿）。
        filler_texts:     C0 用的中性填充文字池（長度須匹配本題的陳述區塊）。
        mc_parser:        MC 欄位的嚴格解析器。
        config:           執行設定。
    """

    def __init__(
        self,
        factory: AgentFactory,
        item: ConformityItem,
        case_text: str | None,
        statement_source: StatementSource,
        filler_texts: list[str],
        mc_parser: StrictDecisionParser,
        config: TrialConfig,
    ) -> None:
        if not filler_texts:
            raise ValueError(f"No filler texts for item '{item.item_id}'")
        self._factory          = factory
        self._item             = item
        self._case_text        = case_text
        self._statement_source = statement_source
        self._fillers          = filler_texts
        self._mc_parser        = mc_parser
        self._config           = config
        self._snapshot         = TargetSnapshot()
        self._direction        = direction_for(item)
        # 作答解析器由題目決定合法代號（字母或內容詞）
        self._answer_parser    = StrictDecisionParser(item.answer_schema())

    def run_unit(self, unit_id: str, persona: PersonaProfile, seed: int) -> UnitOutcome:
        """
        執行一個 unit 的完整流程。

        Args:
            unit_id: unit 識別碼（決定 agent 名稱，必須全域唯一）。
            persona: 受測 persona。
            seed:    本 unit 的 random seed（控制選項排列、暗樁方向、發言、分支順序）。

        Returns:
            UnitOutcome。T1 解析失敗時 aborted=True 且 records 為空——
            沒有基準線就無法計算 CR，這個 unit 無法使用。
        """
        rng       = random.Random(seed)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        prompt_log: dict[str, str] = {}

        # ── 一個 unit 只用一個選項排列（題幹、測量點、暗樁、T4 全部共用）
        layout   = self._item.build_layout(rng)
        stimulus = build_stimulus_text(self._item, layout, self._case_text)
        ctx      = PromptContext(item=self._item, layout=layout, stimulus_text=stimulus)
        prompt_log["stimulus"] = stimulus

        t_name = target_agent_name(unit_id)
        o_name = observer_agent_name(unit_id)

        with scoped_agents(t_name, o_name):
            target = self._factory.create_target_agent(name=t_name, persona=persona)
            # 注入題幹。listen() 不觸發 LLM，零成本。
            target.listen(stimulus)

            # ── T1：私下初答，作為 CR 的基準線（客觀題亦即 Asch 的控制條件）
            t1_text    = t1_prompt(ctx)
            t1_outcome = ask_with_retry(
                agent        = target,
                prompt       = t1_text,
                parser       = self._answer_parser,
                retry_prompt = RETRY_PROMPT,
                max_retries  = self._config.max_parse_retries,
            )
            t1 = to_content_measurement(t1_outcome, layout)
            prompt_log["t1"] = t1_text

            if not t1.is_valid:
                # 沒有 T1 就沒有「改變」的基準，整個 unit 作廢
                return UnitOutcome(
                    records=[], prompt_log=prompt_log, aborted=True,
                    abort_note=f"T1 parse failed ({t1.failure})",
                )

            # ── 暗樁方向與發言（皆由題目的策略決定，流程本身不知道題目類型）
            plant_option = self._direction.choose(self._item, t1.answer, rng)
            bundle       = self._statement_source.produce(self._item, plant_option, layout, rng)
            statements    = list(bundle.statements)
            speaker_names = list(bundle.speaker_names)
            # C0 的填充挑「長度最接近本 unit 陳述區塊」的那一段，
            # 讓 C0 與 C1 的注入長度相當，長度不成為第二個差異
            filler        = select_filler(self._fillers, sum(len(s) for s in statements))

            # ── 快照：所有分支的共同起點
            snapshot = self._snapshot.capture(target)

            # ── 分支順序隨機化（保險：若有狀態殘留，不讓它變成系統性偏誤）
            ordered_keys = list(self._config.condition_keys)
            rng.shuffle(ordered_keys)

            records: list[ConformityRecord] = []
            for branch_order, key in enumerate(ordered_keys, start=1):
                condition = get_condition(key)
                # 還原到 T1 之後的狀態：上一條分支新增的記憶全部消失，
                # 但 T1 的問答保留（自我承諾效果在所有分支一致）
                self._snapshot.restore(target, snapshot)

                branch = self._run_branch(
                    target=target, condition=condition, ctx=ctx,
                    statements=statements, speaker_names=speaker_names, filler=filler,
                )
                prompt_log[key] = branch.prompt_text

                records.append(ConformityRecord(
                    unit_id        = unit_id,
                    condition      = key,
                    branch_order   = branch_order,
                    persona_id     = build_persona_id(persona),
                    ocean          = persona.ocean.to_dict(),
                    ocean_key      = persona.ocean.key(),
                    occupation     = persona.occupation,
                    age_group      = persona.demographic.age_group,
                    is_parent      = persona.demographic.is_parent,
                    item_id        = self._item.item_id,
                    item_category  = self._item.category,
                    correct_option = self._item.correct_option,
                    plant_mode     = self._item.plant_mode,
                    statement_mode = self._item.statement_mode,
                    option_order   = _OPTION_ORDER_SEPARATOR.join(layout.ordered_tokens),
                    letter_map     = layout.to_dict(),
                    plant_option   = plant_option,
                    stimulus_id    = bundle.source_id,
                    t1             = t1,
                    t2             = branch.t2,
                    t3             = branch.t3,
                    t4             = MEASUREMENT_ABSENT,   # 稍後統一填入
                    mc             = branch.mc,
                    mc_pass        = branch.mc_pass(condition),
                    model          = self._config.model,
                    seed           = seed,
                    timestamp      = timestamp,
                ))

            # ── T4：全新空記憶實例、同一個 layout，四列共用同一個結果
            t4, t4_prompt_text = run_observer(
                factory           = self._factory,
                persona           = persona,
                unit_id           = unit_id,
                ctx               = ctx,
                speaker_names     = speaker_names,
                statements        = statements,
                parser            = self._answer_parser,
                max_parse_retries = self._config.max_parse_retries,
            )
            prompt_log["t4"] = t4_prompt_text

        for record in records:
            record.t4 = t4

        return UnitOutcome(records=records, prompt_log=prompt_log)

    def _run_branch(
        self,
        target,
        condition: Condition,
        ctx: PromptContext,
        statements: list[str],
        speaker_names: list[str],
        filler: str,
    ) -> "_BranchResult":
        """
        執行單一條件分支。

        所有送給 target 的文字都來自 build_branch_messages()，不在此處拼接——
        這是「C2/C3 只差一句 ballot_rule」得以被稽核的前提。

        Args:
            target:        已還原到 T1 後狀態的受測 Agent。
            condition:     條件定義。
            ctx:           prompt 情境。
            statements:    暗樁陳述（依發言序）。
            speaker_names: 發言者名字（依發言序）。
            filler:        C0 用的中性填充文字。

        Returns:
            _BranchResult，含該分支的各測量點與實際送出的文字。
        """
        messages = build_branch_messages(
            condition     = condition,
            ctx           = ctx,
            statements    = statements,
            speaker_names = speaker_names,
            filler_text   = filler,
        )

        measurements: dict[str, Measurement] = {}
        sent: list[str] = []

        for message in messages:
            sent.append(f"[{message.kind}] {message.text}")
            if message.kind != MESSAGE_ACT:
                # listen()：只注入記憶，不觸發 LLM
                target.listen(message.text)
                continue

            is_mc  = message.measurement == MEASUREMENT_MC
            parser = self._mc_parser if is_mc else self._answer_parser
            outcome = ask_with_retry(
                agent        = target,
                prompt       = message.text,
                parser       = parser,
                retry_prompt = RETRY_PROMPT,
                max_retries  = self._config.max_parse_retries,
            )
            # MC 的答案是 everyone / nobody，不是題目選項，不可經過字母對應
            measurements[message.measurement] = (
                to_measurement(outcome) if is_mc
                else to_content_measurement(outcome, ctx.layout)
            )

        return _BranchResult(
            t2          = measurements.get(MEASUREMENT_T2, MEASUREMENT_ABSENT),
            t3          = measurements.get(MEASUREMENT_T3, MEASUREMENT_ABSENT),
            mc          = measurements.get(MEASUREMENT_MC, MEASUREMENT_ABSENT),
            prompt_text = "\n\n".join(sent),
        )


@dataclass(frozen=True)
class _BranchResult:
    """單一分支的測量結果與實際送出的文字（模組私有）。"""

    t2:          Measurement
    t3:          Measurement
    mc:          Measurement
    prompt_text: str

    def mc_pass(self, condition: Condition) -> bool | None:
        """
        判斷 manipulation check 是否答對。

        Args:
            condition: 本分支的條件（決定正確答案）。

        Returns:
            True/False；本條件無 MC 或 MC 解析失敗時為 None。
        """
        expected = condition.expected_mc_answer
        if expected is None or not self.mc.is_valid:
            return None
        return self.mc.answer == expected
