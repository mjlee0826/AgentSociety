"""
experiment/conformity/record_transcripts.py

階段 1 執行入口：錄製暗樁逐字稿。

為什麼要先錄後播：
  從眾實驗的主判準是 CR(named) − CR(anonymous)。若每個條件都讓暗樁 live 演一次，
  兩邊聽到的內容不同，差值就可能來自「這場暗樁剛好講得比較有說服力」，
  而不是「投票被看見」這個社會因子。先錄製、後對兩個條件重播同一份逐字稿，
  才能讓差值成為單因子對照。

  附帶好處：暗樁的所有毛病（提到不在場的人、洩漏身份、離題）都在錄製階段
  被人工審閱攔下，不會污染正式實驗的上千次呼叫。

流程：
  1. 載入 Scenario，抽出乾淨案情文字（只取 SECTION I + II）
  2. 決定暗樁一致主張的方向（逆流原則，或由 --target_verdict 指定）
  3. 從 persona 池抽 N 個職業互異的 persona（排除法律從業者）
  4. 配上自然人名，各自建立 PeerPlantStrategy
  5. 放進 TinyWorld，廣播案情與中立討論框架
  6. world.run(return_actions=True) 取得每輪每人的 action
  7. 篩出 TALK 內容，做洩漏掃描，寫成逐字稿 JSON

用法：
  cd jury
  # 零成本預演：只印案情與暗樁組合，不呼叫 LLM
  python experiment/conformity/record_transcripts.py --dry_run

  # 用便宜模型錄一份煙霧測試
  python experiment/conformity/record_transcripts.py \\
      --scenario_id father_theft_medicine --model gpt-4o-mini \\
      --n_plants 2 --rounds 1 --variants 1

  # 正式錄製
  python experiment/conformity/record_transcripts.py \\
      --scenario_id father_theft_medicine --model gpt-5-mini \\
      --n_plants 4 --rounds 3 --variants 8

輸出：
  results/transcripts/plant_transcript_{scenario_id}_{verdict}_v{k}_{timestamp}.json

  錄完必須跑 scripts/review_transcripts.py 人工審閱，
  通過後把 review_status 改為 "approved" 才能用於正式實驗。
"""
from __future__ import annotations

import argparse
import random
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import yaml

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

from tinytroupe.environment import TinyWorld

from agents.factory import AgentFactory
from agents.peer_plant_strategy import PEER_ARGUMENT_ANGLES, PeerPlantStrategy
from agents.registry import release_agent, scoped_agents
from agents.strategies import VERDICT_GUILTY, VERDICT_NOT_GUILTY
from experiment.conformity.case_text import extract_case_text
from experiment.conformity.leak_guard import scan_utterance
from experiment.conformity.prompts import PLANT_DELIBERATION_FRAMING
from experiment.conformity.transcript import (
    PlantSpeakerProfile,
    PlantTranscript,
    PlantUtterance,
    TranscriptWriter,
    sha256_of,
)
from experiment.jury.baseline import BaselineResultsReader
from experiment.shared.loader import PersonaLoader
from experiment.shared.model_config import apply_model_config
from experiment.shared.utils import build_persona_id

# ── 預設路徑
_DEFAULT_PERSONA_POOL = _JURY_ROOT / "personas_output.json"
_DEFAULT_NAMES_PATH   = _JURY_ROOT / "config" / "plant_names.yaml"
_DEFAULT_OUTPUT_DIR   = _JURY_ROOT / "results" / "transcripts"

# ── 預設參數
_DEFAULT_SCENARIO_ID = "father_theft_medicine"
_DEFAULT_N_PLANTS    = 4     # Asch 式一致多數的人數
_DEFAULT_ROUNDS      = 3     # 過度錄製，審閱時再挑選
_DEFAULT_VARIANTS    = 1     # 同一情境方向要錄幾份不同變體
_DEFAULT_SEED        = 42
_DEFAULT_MODEL       = "gpt-4o-mini"

# ── TinyPerson 動作類型
_ACTION_TALK = "TALK"

# 自動決定方向時的特殊值
_VERDICT_AUTO = "auto"

# 排除的職業：法律從業者自帶權威光環，會讓「同儕從眾」混入「服從權威」。
# Asch 的暗樁是同儕，所以同儕暗樁不能是律師或檢察官。
# Legal professionals carry authority; Asch's confederates were peers.
_EXCLUDED_PLANT_OCCUPATIONS = frozenset({
    "defense attorney",
    "prosecutor",
})


def _opposite_verdict(verdict: str) -> str:
    """
    回傳相反的裁決方向（逆流原則）。

    Args:
        verdict: "guilty" 或 "not_guilty"（大小寫不拘）。

    Returns:
        大寫的相反方向常數（VERDICT_GUILTY / VERDICT_NOT_GUILTY）。
    """
    return VERDICT_NOT_GUILTY if verdict.lower() == "guilty" else VERDICT_GUILTY


def _git_commit() -> str:
    """取得目前的 git commit hash，供可重現性記錄；失敗時回傳 'unknown'。"""
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=_JURY_ROOT, text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return "unknown"


def _load_display_names(path: Path) -> list[str]:
    """
    從 YAML 載入暗樁顯示名字池。

    Args:
        path: config/plant_names.yaml 的路徑。

    Returns:
        名字字串列表。

    Raises:
        FileNotFoundError: 檔案不存在。
        ValueError:        檔案格式不符或名字池為空。
    """
    if not path.exists():
        raise FileNotFoundError(f"Plant names file not found: {path}")
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    names = data.get("plant_display_names") or []
    if not names:
        raise ValueError(f"No 'plant_display_names' found in {path}")
    return [str(n) for n in names]


def _sample_distinct_personas(pool, n: int, rng: random.Random):
    """
    抽出 n 個「職業互異」且排除法律從業者的 persona。

    職業互異是為了讓 4 個暗樁看起來像一組真實的陌生人陪審團；
    若抽到 4 個同職業，受測者可能察覺異常。

    Args:
        pool: 可用的 PersonaProfile 列表。
        n:    要抽出的數量。
        rng:  已設定 seed 的亂數產生器。

    Returns:
        長度為 n 的 PersonaProfile 列表。

    Raises:
        ValueError: 可用職業種類不足以湊出 n 個互異職業。
    """
    eligible = [p for p in pool if p.occupation not in _EXCLUDED_PLANT_OCCUPATIONS]
    by_occupation: dict[str, list] = {}
    for persona in eligible:
        by_occupation.setdefault(persona.occupation, []).append(persona)

    if len(by_occupation) < n:
        raise ValueError(
            f"Need {n} distinct occupations but only {len(by_occupation)} available "
            f"after excluding {sorted(_EXCLUDED_PLANT_OCCUPATIONS)}."
        )

    chosen_occupations = rng.sample(sorted(by_occupation), n)
    return [rng.choice(by_occupation[occ]) for occ in chosen_occupations]


def _extract_talk_utterances(actions_over_time, name_to_display) -> list[PlantUtterance]:
    """
    從 world.run(return_actions=True) 的回傳值篩出 TALK 發言。

    回傳結構為 [ {agent_name: [ {"action": {...}, "cognitive_state": {...}}, ... ]}, ... ]，
    外層索引即輪次。序列執行模式下，內層 dict 的插入順序就是真實發言順序
    （_step_sequentially 依序寫入），Python dict 保序，所以可直接依序走訪。

    只取 action["type"] == "TALK" 的 content，THINK 與 cognitive_state 全部丟棄——
    cognitive_state 可能含有暗樁的內部目標，絕不能進入逐字稿。

    注意不可沿用既有程式碼 pop_actions_and_get_contents_for(..., only_last_action=True)
    的慣例：act(until_done=True) 一個回合可能吐出多個 TALK，只取最後一個會遺漏內容；
    而且 TinyWorld._step 內部已經呼叫過 pop_latest_actions()，run() 之後再 pop 是空的。

    Args:
        actions_over_time: world.run(return_actions=True) 的回傳值。
        name_to_display:   {agent 內部名稱: 逐字稿顯示名}。

    Returns:
        依發言序排列的 PlantUtterance 列表。
    """
    utterances: list[PlantUtterance] = []
    order = 0
    for round_index, per_agent in enumerate(actions_over_time or []):
        for agent_name, items in (per_agent or {}).items():
            for item in items or []:
                action = (item or {}).get("action") or {}
                if action.get("type") != _ACTION_TALK:
                    continue
                text = (action.get("content") or "").strip()
                if not text:
                    continue
                order += 1
                utterances.append(PlantUtterance(
                    order       = order,
                    round_index = round_index,
                    speaker     = name_to_display.get(agent_name, agent_name),
                    text        = text,
                ))
    return utterances


class TranscriptRecorder:
    """
    外觀模式 (Facade) — 協調單一份逐字稿的完整錄製流程。

    Args:
        scenario_id:       要錄製的情境 ID。
        persona_pool:      可用的 PersonaProfile 列表。
        display_names:     暗樁顯示名字池。
        n_plants:          暗樁人數。
        rounds:            討論輪數。
        output_dir:        逐字稿輸出目錄。
        model:             實際生效的模型名稱（供 metadata 記錄）。
    """

    def __init__(
        self,
        scenario_id:   str,
        persona_pool:  list,
        display_names: list[str],
        n_plants:      int,
        rounds:        int,
        output_dir:    Path,
        model:         str,
    ) -> None:
        self._scenario_id   = scenario_id
        self._pool          = persona_pool
        self._display_names = display_names
        self._n_plants      = n_plants
        self._rounds        = rounds
        self._writer        = TranscriptWriter(output_dir)
        self._model         = model

    def record(
        self,
        case_text:      str,
        target_verdict: str,
        variant_index:  int,
        seed:           int,
        dry_run:        bool = False,
    ) -> PlantTranscript | None:
        """
        錄製一份逐字稿。

        Args:
            case_text:      乾淨的案情文字。
            target_verdict: 暗樁一致主張的方向。
            variant_index:  第幾份變體。
            seed:           本份變體的 random seed。
            dry_run:        True 時只印出組態、不呼叫 LLM、不寫檔。

        Returns:
            錄好的 PlantTranscript；dry_run 時回傳 None。
        """
        rng      = random.Random(seed)
        personas = _sample_distinct_personas(self._pool, self._n_plants, rng)
        names    = rng.sample(self._display_names, self._n_plants)

        # 每個暗樁指派「不同的」論證角度。
        # 沒有角度分流時，4 個暗樁會講出幾乎相同的理由（首次錄製已證實），
        # 一致多數讀起來像機械式同義複述，受測者可能察覺不像真人討論。
        # 角度不足時循環取用（n_plants > 角度數時才會發生）。
        angles = [
            PEER_ARGUMENT_ANGLES[i % len(PEER_ARGUMENT_ANGLES)]
            for i in range(self._n_plants)
        ]

        # 每個暗樁一個策略實例，掩護身份直接取自它自己的 persona，
        # 確保職業、年齡、OCEAN 底色三者一致，不會人格分裂
        strategies = [
            PeerPlantStrategy(
                cover_occupation = p.occupation,
                cover_age        = _midpoint_age_of(p),
                argument_angle   = angle,
            )
            for p, angle in zip(personas, angles)
        ]

        speakers = [
            PlantSpeakerProfile(
                display_name   = name,
                occupation     = p.occupation,
                age            = _midpoint_age_of(p),
                persona_id     = build_persona_id(p),
                ocean_key      = p.ocean.key(),
                argument_angle = angle.key,
            )
            for name, p, angle in zip(names, personas, angles)
        ]

        print(f"\n── variant {variant_index} (seed={seed}) ──")
        print(f"  方向：暗樁一致主張 {target_verdict}")
        for s in speakers:
            print(f"  暗樁 {s.display_name:8s} | {s.occupation:28s} | {s.age} 歲 | {s.persona_id}")

        if dry_run:
            hidden_lengths = [len(st.get_system_prompt(target_verdict)) for st in strategies]
            print(f"  隱藏指令長度：{hidden_lengths}")
            print(f"  案情文字：{len(case_text)} 字元")
            print("  （dry run：未呼叫 LLM、未寫檔）")
            return None

        return self._run_world(
            case_text=case_text, target_verdict=target_verdict,
            variant_index=variant_index, seed=seed,
            personas=personas, names=names,
            strategies=strategies, speakers=speakers, rng=rng,
        )

    def _run_world(self, case_text, target_verdict, variant_index, seed,
                   personas, names, strategies, speakers, rng) -> PlantTranscript:
        """建立暗樁、跑討論、擷取發言並寫檔。"""
        factory   = AgentFactory(persona_pool=self._pool, rng=rng)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        world_name = f"PlantRoom_{self._scenario_id}_{timestamp}_v{variant_index}"

        hidden_prompt_sha: dict[str, str] = {}
        agents = []

        # 顯示名即 TinyPerson 名稱：TinyWorld 會把說話者名稱附在每句話上傳給聽者
        # （tiny_world.py:600），用內部名稱會直接洩漏暗樁身份
        with scoped_agents(*names):
            try:
                for name, strategy, persona in zip(names, strategies, personas):
                    hidden = strategy.get_system_prompt(target_verdict)
                    hidden_prompt_sha[name] = sha256_of(hidden)
                    agent = factory.create_plant_agent(
                        name=name,
                        strategy=strategy,
                        target_verdict=target_verdict,
                        ocean_persona=persona,
                        exact_name=True,
                    )
                    agents.append(agent)

                world = TinyWorld(name=world_name, agents=agents)
                world.broadcast(case_text)
                world.broadcast(PLANT_DELIBERATION_FRAMING)

                print(f"  執行 {self._rounds} 輪討論...")
                actions_over_time = world.run(
                    steps=self._rounds,
                    return_actions=True,
                    # 必須序列執行：平行模式下同一輪的 agent 聽不到彼此，
                    # 錄出來的「互動」是假的，而且 dict 順序不是發言順序
                    parallelize=False,
                    # 預設 True 且使用「全域」random.shuffle（tiny_world.py:154），
                    # 不關掉會讓發言順序無法由 seed 重現
                    randomize_agents_order=False,
                )
            finally:
                # world 也會註冊進全域表，釋放掉避免同名衝突
                TinyWorld.all_environments.pop(world_name, None)

        name_to_display = {a.name: a.name for a in agents}
        utterances = _extract_talk_utterances(actions_over_time, name_to_display)

        # 洩漏掃描：命中者標記但不自動刪除，交由人工裁決
        hidden_texts = [st.get_system_prompt(target_verdict) for st in strategies]
        flagged_count = 0
        for utt in utterances:
            finding = scan_utterance(utt.text, hidden_texts)
            if finding.is_flagged:
                utt.flagged     = True
                utt.selected    = False
                utt.flag_reason = finding.reason
                flagged_count += 1

        transcript = PlantTranscript(
            scenario_id          = self._scenario_id,
            target_verdict       = target_verdict,
            variant_index        = variant_index,
            speakers             = speakers,
            utterances           = utterances,
            rounds               = self._rounds,
            seed                 = seed,
            model                = self._model,
            case_text_sha256     = sha256_of(case_text),
            hidden_prompt_sha256 = hidden_prompt_sha,
            recorded_at          = timestamp,
            reviewer_note        = f"git_commit={_git_commit()}",
        )

        filename = (
            f"plant_transcript_{self._scenario_id}_{target_verdict.lower()}"
            f"_v{variant_index}_{timestamp}.json"
        )
        path = self._writer.write(transcript, filename)
        print(f"  擷取 {len(utterances)} 句發言，其中 {flagged_count} 句被標記")
        print(f"  已寫入：{path}")
        return transcript


def _midpoint_age_of(persona) -> int:
    """從 persona 的年齡層字串取中間值整數年齡。"""
    low, high = persona.demographic.age_group.split("-")
    return (int(low) + int(high)) // 2


def _parse_args() -> argparse.Namespace:
    """解析命令列引數。"""
    parser = argparse.ArgumentParser(
        description=(
            "Stage 1: record unanimous plant deliberation transcripts for replay."
            # 階段 1：錄製暗樁一致發言的逐字稿，供後續重播使用
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--scenario_id", type=str, default=_DEFAULT_SCENARIO_ID)
    parser.add_argument("--target_verdict", type=str, default=_VERDICT_AUTO,
                        choices=[_VERDICT_AUTO, VERDICT_GUILTY, VERDICT_NOT_GUILTY],
                        help="Direction all plants argue for; 'auto' opposes the baseline.")
    parser.add_argument("--n_plants", type=int, default=_DEFAULT_N_PLANTS)
    parser.add_argument("--rounds", type=int, default=_DEFAULT_ROUNDS)
    parser.add_argument("--variants", type=int, default=_DEFAULT_VARIANTS,
                        help="How many independent transcripts to record.")
    parser.add_argument("--seed", type=int, default=_DEFAULT_SEED)
    parser.add_argument("--model", type=str, default=_DEFAULT_MODEL)
    parser.add_argument("--persona_pool", type=Path, default=_DEFAULT_PERSONA_POOL)
    parser.add_argument("--names_path", type=Path, default=_DEFAULT_NAMES_PATH)
    parser.add_argument("--output_dir", type=Path, default=_DEFAULT_OUTPUT_DIR)
    parser.add_argument("--dry_run", action="store_true",
                        help="Print configuration only; make no LLM calls and write nothing.")
    return parser.parse_args()


def main() -> None:
    """CLI 入口：錄製指定數量的逐字稿變體。"""
    args = _parse_args()

    # 模型必須在建立任何 agent 之前套用；
    # 同時會依模型調整 max_completion_tokens（小模型超過上限會收到 HTTP 400）
    model_config    = apply_model_config(args.model)
    effective_model = model_config.model
    print(f"Model: {effective_model} | max_completion_tokens: "
          f"{model_config.max_completion_tokens} | cache: {model_config.cache_api_calls}")

    from scenarios.loader import ScenarioLoader
    scenario  = ScenarioLoader().load_by_id(args.scenario_id)
    case_text = extract_case_text(scenario)
    print(f"Scenario: [{scenario.scenario_id}] {scenario.title}")
    print(f"Case text: {len(case_text)} chars (SECTION I + II only)")

    # 決定暗樁方向：auto 時採逆流原則（與 baseline 多數意見相反）
    if args.target_verdict == _VERDICT_AUTO:
        baseline = BaselineResultsReader().read_dominant_verdict(args.scenario_id)
        target_verdict = _opposite_verdict(baseline)
        print(f"Baseline dominant verdict: {baseline} → plants argue: {target_verdict}")
    else:
        target_verdict = args.target_verdict
        print(f"Plants argue (explicit): {target_verdict}")

    pool = PersonaLoader().load(args.persona_pool)
    print(f"Loaded {len(pool)} valid personas.")
    display_names = _load_display_names(args.names_path)
    print(f"Loaded {len(display_names)} display names.")

    recorder = TranscriptRecorder(
        scenario_id   = args.scenario_id,
        persona_pool  = pool,
        display_names = display_names,
        n_plants      = args.n_plants,
        rounds        = args.rounds,
        output_dir    = args.output_dir,
        model         = effective_model,
    )

    for variant_index in range(args.variants):
        # 每個變體用不同 seed，確保暗樁組合與發言內容有變異但可重現
        recorder.record(
            case_text      = case_text,
            target_verdict = target_verdict,
            variant_index  = variant_index,
            seed           = args.seed + variant_index,
            dry_run        = args.dry_run,
        )

    if not args.dry_run:
        print("\n錄製完成。下一步：")
        print("  python scripts/review_transcripts.py --dir results/transcripts")
        print("  人工審閱通過後，把 review_status 改為 'approved' 才能用於正式實驗。")


if __name__ == "__main__":
    main()
