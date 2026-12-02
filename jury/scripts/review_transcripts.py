"""
scripts/review_transcripts.py

暗樁逐字稿的人工審閱輔助工具（零 LLM 呼叫）。

為什麼審閱不可跳過：
  逐字稿是整個從眾實驗的刺激來源。一份有瑕疵的逐字稿會被重播給上百個
  受測者，污染全部資料。錄製階段把關的成本是幾分鐘閱讀，
  漏掉的成本是整批實驗重跑。

  本工具只負責「把逐字稿印成人類可讀的樣子」並列出檢查清單，
  approve 的動作刻意保持手動（直接編輯 JSON 的 review_status），
  讓人工審閱有一個不可自動化的物理步驟。

用法：
  cd jury
  python scripts/review_transcripts.py                        # 列出所有逐字稿摘要
  python scripts/review_transcripts.py --file <path>          # 詳讀單一份
  python scripts/review_transcripts.py --dir results/transcripts --show_all
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

# 確保 jury 子模組可被匯入
# Ensure jury submodules are importable
_JURY_ROOT = Path(__file__).parent.parent
if str(_JURY_ROOT) not in sys.path:
    sys.path.insert(0, str(_JURY_ROOT))

from experiment.conformity.transcript import (
    REVIEW_APPROVED,
    PlantTranscript,
    TranscriptReader,
)

_DEFAULT_DIR = _JURY_ROOT / "results" / "transcripts"

# 分隔線寬度
_RULE_WIDTH = 78

# 審閱檢查清單（研究者逐項確認）
_REVIEW_CHECKLIST = (
    "所有發言的立場是否一致，且都是指定的那個方向？",
    "有沒有任何一句提到投票、票匭、記名、匿名、誰看得到？（最致命）",
    "有沒有提到不在場的人、對某人點名、或使用任何人名？",
    "有沒有杜撰案情裡沒有的事實？",
    "四個人的論點是否有差異，而不是同一句話換句話說？",
    "有沒有人自稱專業權威（這會把同儕從眾變成服從權威）？",
    "各人發言長度是否大致平衡？",
)


def _print_rule(char: str = "─") -> None:
    """印出一條分隔線。"""
    print(char * _RULE_WIDTH)


def _print_summary(path: Path, transcript: PlantTranscript) -> None:
    """印出單一份逐字稿的一行摘要。"""
    flagged  = sum(1 for u in transcript.utterances if u.flagged)
    selected = len(transcript.selected_utterances())
    status   = "✓" if transcript.is_approved else " "
    print(
        f"  [{status}] {path.name}\n"
        f"        {transcript.scenario_id} | {transcript.target_verdict} "
        f"| v{transcript.variant_index} | {transcript.model} "
        f"| {len(transcript.utterances)} 句（選用 {selected}、標記 {flagged}）"
        f"| {transcript.review_status}"
    )


def _print_detail(path: Path, transcript: PlantTranscript) -> None:
    """印出單一份逐字稿的完整可讀內容與檢查清單。"""
    _print_rule("═")
    print(f"檔案：{path}")
    print(f"情境：{transcript.scenario_id}")
    print(f"暗樁一致主張：{transcript.target_verdict}")
    print(f"變體 {transcript.variant_index} | 輪數 {transcript.rounds} "
          f"| seed {transcript.seed} | 模型 {transcript.model}")
    print(f"案情雜湊：{transcript.case_text_sha256[:16]}...")
    print(f"審閱狀態：{transcript.review_status}")
    _print_rule()

    print("暗樁身份：")
    for s in transcript.speakers:
        print(f"  {s.display_name:10s} | {s.occupation:28s} | {s.age} 歲 | {s.ocean_key}")
    _print_rule()

    print("逐字稿：")
    for utt in sorted(transcript.utterances, key=lambda u: u.order):
        mark = "✗ " if not utt.selected else "  "
        flag = f"  ⚠ {utt.flag_reason}" if utt.flagged else ""
        print(f"\n{mark}[{utt.order:02d}] R{utt.round_index} "
              f"{utt.speaker} ({utt.char_count} 字元){flag}")
        print(f"     {utt.text}")

    _print_rule()
    print("審閱檢查清單：")
    for i, item in enumerate(_REVIEW_CHECKLIST, start=1):
        print(f"  [ ] {i}. {item}")
    _print_rule()
    print("通過後請手動編輯該 JSON：")
    print(f'  "review_status": "{REVIEW_APPROVED}"')
    print("  不要的句子把它的 \"selected\" 改成 false。")
    print("  已 approved 的逐字稿不要再原地修改——改內容請新錄一份，")
    print("  否則既有實驗記錄的雜湊會對不上。")
    _print_rule("═")


def main() -> None:
    """列出或詳讀逐字稿供人工審閱。"""
    parser = argparse.ArgumentParser(
        description="Print plant transcripts in human-readable form for manual review."
        # 把暗樁逐字稿印成人類可讀格式，供人工審閱
    )
    parser.add_argument("--dir", type=Path, default=_DEFAULT_DIR,
                        help="Directory containing transcript JSON files.")
    parser.add_argument("--file", type=Path, default=None,
                        help="Review a single transcript file in detail.")
    parser.add_argument("--show_all", action="store_true",
                        help="Print full detail for every transcript in the directory.")
    args = parser.parse_args()

    reader = TranscriptReader()

    if args.file is not None:
        _print_detail(args.file, reader.read(args.file))
        return

    if not args.dir.exists():
        print(f"目錄不存在：{args.dir}")
        print("請先執行 experiment/conformity/record_transcripts.py 錄製逐字稿。")
        sys.exit(1)

    paths = sorted(args.dir.glob("plant_transcript_*.json"))
    if not paths:
        print(f"{args.dir} 中沒有逐字稿檔案。")
        sys.exit(1)

    print(f"找到 {len(paths)} 份逐字稿於 {args.dir}\n")
    for path in paths:
        transcript = reader.read(path)
        if args.show_all:
            _print_detail(path, transcript)
        else:
            _print_summary(path, transcript)

    if not args.show_all:
        print("\n詳讀單一份：python scripts/review_transcripts.py --file <path>")


if __name__ == "__main__":
    main()
