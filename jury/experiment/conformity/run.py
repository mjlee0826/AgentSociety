"""
experiment/conformity/run.py

從眾實驗執行入口（多題目）。

流程：
  1. 套用模型設定（必須在建立任何 agent 之前）
  2. 載入題目定義（config/conformity_items.yaml）並篩選要跑的 item
  3. 抽取受測 persona——**所有 item 共用同一批**，跨題目比較時人格變項受控
  4. 對每個 item：
       - 陪審案：抽出案情（截斷點由 item 決定），載入兩個方向的已審閱逐字稿
       - 選擇題：題幹由 item 內嵌定義，暗樁發言由模板產生
       - 依發言形式取用對應的填充池
       - 逐 unit 並行執行；每個 unit 的所有條件列一次寫入
  5. 每個 item 各自寫 run_meta.json、trials.jsonl、prompts/

用法：
  cd jury
  # 零成本預演：列出每個 item 的組態與抽到的 persona，不呼叫 LLM
  python experiment/conformity/run.py --dry_run

  # 跑 config 裡列出的全部 item
  python experiment/conformity/run.py

  # 只跑部分 item
  python experiment/conformity/run.py --items asch_line latitude

  # 中斷後重跑同一指令即可續跑（依各 item 的 trials.jsonl 跳過已完成的 unit）

輸出：
  results/conformity/{experiment_id}/{item_id}/trials.jsonl
  results/conformity/{experiment_id}/{item_id}/run_meta.json
  results/conformity/{experiment_id}/{item_id}/prompts/{unit_id}_{stage}.txt
"""
from __future__ import annotations

import argparse
import hashlib
import random
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

import yaml

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

from agents.factory import AgentFactory
from experiment.conformity.case_text import extract_case_text
from experiment.conformity.conditions import (
    MC_ANSWER_EVERYONE,
    MC_ANSWER_NOBODY,
    get_condition,
)
from experiment.conformity.fillers import load_filler_pools, pool_for
from experiment.conformity.items import (
    STATEMENT_MODE_ANSWER_ONLY,
    ConformityItem,
    load_items,
)
from experiment.conformity.models import OPTIONS
from experiment.conformity.parser import StrictDecisionParser
from experiment.conformity.statements import (
    RecordedStatementSource,
    StatementSource,
    TemplatedStatementSource,
    load_display_names,
)
from experiment.conformity.store import TrialStore
from experiment.conformity.transcript import PlantTranscript, TranscriptReader
from experiment.conformity.trial import TrialConfig, TrialRunner
from experiment.shared.loader import PersonaLoader
from experiment.shared.model_config import apply_model_config
from experiment.shared.sampler import PersonaSampler
from experiment.shared.schemas import DecisionSchema
from scenarios.loader import ScenarioLoader

_DEFAULT_CONFIG_PATH  = _JURY_ROOT / "config" / "conformity.yaml"
_DEFAULT_PERSONA_POOL = _JURY_ROOT / "personas_output.json"

# MC 的決策格式。valid_choices 必須小寫——解析結果會被強制轉小寫，
# 若宣告成大寫，下游任何 `answer in valid_choices` 的檢查都會誤判
MC_SCHEMA = DecisionSchema(
    field_name    = "MC",
    valid_choices = [MC_ANSWER_EVERYONE, MC_ANSWER_NOBODY],
    error_value   = "mc_parse_error",
)

# unit 識別碼的格式（五位數，排序穩定）
_UNIT_ID_TEMPLATE = "u{index:05d}"
# 由字串衍生整數 seed 時取用的位元組數
_SEED_BYTES = 8


@dataclass(frozen=True)
class RunConfig:
    """從 YAML 載入的執行設定。"""

    experiment_id:       str
    items:               tuple[str, ...]
    conditions:          tuple[str, ...]
    n_targets:           int
    model:               str
    persona_sample_seed: int
    seed:                int
    max_workers:         int
    max_parse_retries:   int
    items_path:          Path
    transcripts_dir:     Path
    fillers_path:        Path
    output_dir:          Path

    @classmethod
    def load(cls, path: Path) -> "RunConfig":
        """
        從 YAML 載入設定。

        Args:
            path: conformity.yaml 的路徑。

        Returns:
            RunConfig 實例。
        """
        with path.open("r", encoding="utf-8") as f:
            raw = yaml.safe_load(f) or {}
        return cls(
            experiment_id       = raw["experiment_id"],
            items               = tuple(raw["items"]),
            conditions          = tuple(raw["conditions"]),
            n_targets           = int(raw["n_targets"]),
            model               = raw["model"],
            persona_sample_seed = int(raw["persona_sample_seed"]),
            seed                = int(raw["seed"]),
            max_workers         = int(raw["max_workers"]),
            max_parse_retries   = int(raw["max_parse_retries"]),
            items_path          = _JURY_ROOT / raw["items_path"],
            transcripts_dir     = _JURY_ROOT / raw["transcripts_dir"],
            fillers_path        = _JURY_ROOT / raw["fillers_path"],
            output_dir          = _JURY_ROOT / raw["output_dir"],
        )


def unit_seed(base_seed: int, item_id: str, index: int) -> int:
    """
    由 (基礎 seed, 題目, unit 序號) 衍生出一個穩定的整數 seed。

    為什麼要把 item 納入：
      所有 item 共用同一批 persona。若 seed 只由序號決定，同一個 persona 在
      asch_line 與 latitude（都是三選一）會拿到**完全相同的字母排列**，
      兩題的位置安排就互相關聯了。把 item 混進 seed 讓每題的排列彼此獨立。

    使用 SHA-256 而非 Python 內建 hash()：內建 hash 對字串有隨機化，
    每次執行結果不同，會破壞可重現性。

    Args:
        base_seed: config 中的基礎 seed。
        item_id:   題目識別碼。
        index:     unit 序號。

    Returns:
        穩定的非負整數 seed。
    """
    digest = hashlib.sha256(f"{base_seed}:{item_id}:{index}".encode("utf-8")).digest()
    return int.from_bytes(digest[:_SEED_BYTES], "big")


def load_approved_transcripts(
    directory: Path,
    scenario_id: str,
) -> dict[str, list[PlantTranscript]]:
    """
    載入指定情境的「已審閱通過」逐字稿，依暗樁主張方向分組。

    只收 review_status == "approved" 的檔案。未審閱的逐字稿可能含有
    提及作答框架、洩漏暗樁身份或杜撰案情外事實的發言，一旦用於正式實驗
    就會污染全部資料。

    Args:
        directory:   逐字稿目錄。
        scenario_id: 只載入此情境的逐字稿。

    Returns:
        {選項內容: 逐字稿列表}，兩個方向都會有 key（可能為空列表）。

    Raises:
        FileNotFoundError: 目錄不存在。
    """
    if not directory.exists():
        raise FileNotFoundError(
            f"Transcripts directory not found: {directory}. "
            "Run experiment/conformity/record_transcripts.py first."
        )

    reader = TranscriptReader()
    by_option: dict[str, list[PlantTranscript]] = {opt: [] for opt in OPTIONS}
    for path in sorted(directory.glob("plant_transcript_*.json")):
        transcript = reader.read(path)
        if transcript.scenario_id != scenario_id or not transcript.is_approved:
            continue
        option = transcript.target_verdict.lower()
        if option in by_option:
            by_option[option].append(transcript)
    return by_option


def build_statement_source(
    item: ConformityItem,
    display_names: tuple[str, ...],
    transcripts_dir: Path,
) -> StatementSource:
    """
    依題目的發言形式建立暗樁發言來源。

    Args:
        item:            題目定義。
        display_names:   暗樁名字池（模板來源用）。
        transcripts_dir: 逐字稿目錄（錄製來源用）。

    Returns:
        對應的 StatementSource。
    """
    if item.statement_mode == STATEMENT_MODE_ANSWER_ONLY:
        return TemplatedStatementSource(display_names)
    return RecordedStatementSource(
        load_approved_transcripts(transcripts_dir, item.scenario_id)
    )


def build_case_text(item: ConformityItem, loader: ScenarioLoader) -> str | None:
    """
    陪審案回傳依 item 截斷點抽出的案情；選擇題回傳 None（題幹由 item 內嵌）。

    Args:
        item:   題目定義。
        loader: 情境載入器。

    Returns:
        案情文字或 None。
    """
    if not item.is_scenario_based:
        return None
    scenario = loader.load_by_id(item.scenario_id)
    return extract_case_text(scenario, keep_until=item.keep_until)


def estimate_calls_per_unit(conditions: tuple[str, ...]) -> int:
    """
    估算每個 unit 的 LLM 呼叫數（不含重試）。

    Args:
        conditions: 要執行的條件識別碼。

    Returns:
        預估呼叫數：T1 + 各條件的 T2/T3/MC + T4。
    """
    calls = 1  # T1
    for key in conditions:
        condition = get_condition(key)
        calls += 1  # T2
        calls += int(condition.runs_t3) + int(condition.runs_mc)
    return calls + 1  # T4


def run_item(
    item: ConformityItem,
    targets: list,
    runner: TrialRunner,
    store: TrialStore,
    base_seed: int,
    max_workers: int,
) -> tuple[int, int]:
    """
    對單一題目執行所有 unit。

    Args:
        item:        題目定義。
        targets:     受測 persona（所有 item 共用同一批）。
        runner:      本題的 TrialRunner。
        store:       本題的輸出儲存。
        base_seed:   基礎 seed。
        max_workers: 並行數。

    Returns:
        (完成數, 作廢數)。
    """
    resume = store.load_resume_state()
    if resume.done_unit_ids:
        print(f"    續跑：跳過 {len(resume.done_unit_ids)} 個已完成的 unit")

    tasks = [
        (_UNIT_ID_TEMPLATE.format(index=i), persona, unit_seed(base_seed, item.item_id, i))
        for i, persona in enumerate(targets)
        if _UNIT_ID_TEMPLATE.format(index=i) not in resume.done_unit_ids
    ]

    completed = aborted = 0
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_unit = {
            executor.submit(runner.run_unit, unit_id, persona, seed): unit_id
            for unit_id, persona, seed in tasks
        }
        # as_completed 迴圈在主執行緒，因此寫檔不需要 lock
        # （沿用 experiment/shared/individual_voting.py:303 的慣例）
        for future in as_completed(future_to_unit):
            unit_id = future_to_unit[future]
            try:
                outcome = future.result()
            except Exception as exc:
                print(f"    ✗ {unit_id}: 執行失敗 {exc!r}")
                aborted += 1
                continue

            store.write_prompt_log(unit_id, outcome.prompt_log)
            if outcome.aborted:
                print(f"    ✗ {unit_id}: 作廢（{outcome.abort_note}）")
                aborted += 1
                continue

            store.append_unit(outcome.records)
            completed += 1
            first = outcome.records[0]
            summary = " ".join(
                f"{r.condition.split('_')[0]}:{r.t2.answer}"
                for r in sorted(outcome.records, key=lambda r: r.condition)
            )
            print(f"    ✓ {unit_id}: T1={first.t1.answer} plant={first.plant_option} | {summary}")
    return completed, aborted


def _parse_args() -> argparse.Namespace:
    """解析命令列引數（未指定者沿用 YAML 設定）。"""
    parser = argparse.ArgumentParser(
        description="Run the conformity experiment across multiple items.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--config", type=Path, default=_DEFAULT_CONFIG_PATH)
    parser.add_argument("--persona_pool", type=Path, default=_DEFAULT_PERSONA_POOL)
    parser.add_argument("--experiment_id", type=str, default=None)
    parser.add_argument("--items", type=str, nargs="+", default=None,
                        help="Item ids to run (default: all items listed in the config).")
    parser.add_argument("--n_targets", type=int, default=None)
    parser.add_argument("--model", type=str, default=None)
    parser.add_argument("--max_workers", type=int, default=None)
    parser.add_argument("--dry_run", action="store_true",
                        help="Print configuration and sampled personas; make no LLM calls.")
    return parser.parse_args()


def main() -> None:
    """CLI 入口。"""
    args   = _parse_args()
    config = RunConfig.load(args.config)

    experiment_id = args.experiment_id or config.experiment_id
    n_targets     = args.n_targets     or config.n_targets
    model         = args.model         or config.model
    max_workers   = args.max_workers   or config.max_workers
    item_ids      = tuple(args.items) if args.items else config.items

    # ── 模型必須在建立任何 agent 之前套用
    model_config = apply_model_config(model)
    print(f"Model: {model_config.model} | max_completion_tokens: "
          f"{model_config.max_completion_tokens} | cache: {model_config.cache_api_calls}")

    # ── 題目
    all_items = load_items(config.items_path)
    unknown = [i for i in item_ids if i not in all_items]
    if unknown:
        raise KeyError(f"Unknown item id(s) {unknown}. Available: {list(all_items)}")
    items = [all_items[i] for i in item_ids]

    # ── 受測者：所有 item 共用同一批，跨題目比較時人格變項受控
    pool    = PersonaLoader().load(args.persona_pool)
    targets = PersonaSampler().select(
        pool, sample_size=n_targets, seed=config.persona_sample_seed, persona_ids_file=None,
    )
    calls = estimate_calls_per_unit(config.conditions)
    print(f"Targets: {len(targets)} persona(s) shared across {len(items)} item(s)")
    print(f"Estimated LLM calls: {len(items)} items x {len(targets)} units x ~{calls} "
          f"= ~{len(items) * len(targets) * calls}\n")

    filler_pools  = load_filler_pools(config.fillers_path)
    display_names = load_display_names()
    loader        = ScenarioLoader()
    mc_parser     = StrictDecisionParser(MC_SCHEMA)
    trial_config  = TrialConfig(
        condition_keys    = config.conditions,
        max_parse_retries = config.max_parse_retries,
        model             = model_config.model,
    )

    totals: dict[str, tuple[int, int]] = {}
    for item in items:
        case_text = build_case_text(item, loader)
        source    = build_statement_source(item, display_names, config.transcripts_dir)
        fillers   = pool_for(item.statement_mode, filler_pools)

        print(f"── {item.item_id}（{item.category} | {item.statement_mode} | "
              f"{item.plant_mode}）──")
        if case_text is not None:
            print(f"    案情：{len(case_text)} 字元（截斷在 SECTION {item.keep_until} 之前）")
        print(f"    選項：{list(item.content_ids)}  正確答案：{item.correct_option}")

        if args.dry_run:
            continue

        # 每個 item 一個 factory：AgentFactory 持有 rng，由固定 seed 建立以利重現
        factory = AgentFactory(persona_pool=pool, rng=random.Random(config.seed))
        runner  = TrialRunner(
            factory          = factory,
            item             = item,
            case_text        = case_text,
            statement_source = source,
            filler_texts     = fillers,
            mc_parser        = mc_parser,
            config           = trial_config,
        )
        store = TrialStore(
            config.output_dir / experiment_id / item.item_id,
            expected_n_conditions=len(config.conditions),
        )
        store.prepare()
        store.write_run_meta({
            "experiment_id":       experiment_id,
            "item_id":             item.item_id,
            "item_category":       item.category,
            "statement_mode":      item.statement_mode,
            "plant_mode":          item.plant_mode,
            "correct_option":      item.correct_option,
            "keep_until":          item.keep_until,
            "case_text_chars":     len(case_text) if case_text else None,
            "conditions":          list(config.conditions),
            "n_targets":           len(targets),
            "seed":                config.seed,
            "persona_sample_seed": config.persona_sample_seed,
            "max_parse_retries":   config.max_parse_retries,
            "effective_model":     model_config.to_dict(),
        })
        totals[item.item_id] = run_item(item, targets, runner, store, config.seed, max_workers)
        print()

    if args.dry_run:
        print("\n[dry run] 抽到的 persona：")
        for i, persona in enumerate(targets):
            print(f"  {_UNIT_ID_TEMPLATE.format(index=i)} | {persona.occupation:28s} | "
                  f"{persona.ocean.key()} | {persona.demographic.age_group}")
        print("\n[dry run] 未呼叫 LLM、未寫檔。")
        return

    print("── 總結 ──")
    for item_id, (done, bad) in totals.items():
        print(f"  {item_id:16s} 完成 {done}，作廢 {bad}")
    print(f"\n結果：{config.output_dir / experiment_id}")


if __name__ == "__main__":
    main()
