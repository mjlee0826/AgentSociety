"""
scripts/rescan_transcripts.py

以目前的洩漏掃描規則重新掃描既有逐字稿（零 LLM 呼叫）。

為什麼需要這支腳本：
  洩漏掃描的關鍵詞清單會隨著實測經驗調整（例如發現 "hidden" 會誤中
  「被告藏東西」、"experiment" 會誤中本案的實驗性藥物）。清單改了之後，
  已經錄好的逐字稿上的 flagged 標記就過時了，但重錄要花錢又會改變刺激內容。

  本腳本只重跑「關鍵詞」比對並更新 flagged / flag_reason / selected。

限制（重要）：
  逐字稿只保存隱藏指令的 SHA-256、不保存原文（隱藏性保證），
  因此「與隱藏指令的 n-gram 逐字重疊」這一項**無法離線重跑**。
  該項只在錄製當下有效。若原本因 n-gram 命中而被標記，重新掃描會讓它
  失去標記——所以預設會保留既有的 verbatim 標記，除非傳入 --drop_verbatim。

用法：
  cd jury
  python scripts/rescan_transcripts.py                    # 預覽，不寫檔
  python scripts/rescan_transcripts.py --apply            # 實際更新檔案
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

from experiment.conformity.leak_guard import scan_utterance
from experiment.conformity.transcript import (
    REVIEW_APPROVED,
    TranscriptReader,
    TranscriptWriter,
)

_DEFAULT_DIR = _JURY_ROOT / "results" / "transcripts"
# 既有 verbatim 標記的原因字串前綴（無法離線重算，預設保留）
_VERBATIM_MARKER = "verbatim:"


def main() -> None:
    """重新掃描並選擇性地更新逐字稿的洩漏標記。"""
    parser = argparse.ArgumentParser(
        description="Re-apply keyword leak scanning to existing transcripts."
        # 以目前的關鍵詞規則重新掃描既有逐字稿
    )
    parser.add_argument("--dir", type=Path, default=_DEFAULT_DIR)
    parser.add_argument("--apply", action="store_true",
                        help="Write the updated flags back to the files.")
    parser.add_argument("--drop_verbatim", action="store_true",
                        help="Also clear verbatim flags (cannot be recomputed offline).")
    args = parser.parse_args()

    paths = sorted(args.dir.glob("plant_transcript_*.json"))
    if not paths:
        print(f"{args.dir} 中沒有逐字稿。")
        sys.exit(1)

    reader = TranscriptReader()
    writer = TranscriptWriter(args.dir)
    total_changed = 0

    for path in paths:
        transcript = reader.read(path)
        if transcript.review_status == REVIEW_APPROVED:
            # 已審閱通過的逐字稿不得原地修改，否則實驗記錄的雜湊會對不上
            print(f"  跳過（已 approved，不可原地修改）：{path.name}")
            continue

        changed: list[str] = []
        for utt in transcript.utterances:
            had_verbatim = _VERBATIM_MARKER in utt.flag_reason
            # 只能重跑關鍵詞比對；n-gram 需要隱藏指令原文，而檔案只存雜湊
            finding = scan_utterance(utt.text, [])

            new_flagged = finding.is_flagged or (had_verbatim and not args.drop_verbatim)
            new_reason  = finding.reason
            if had_verbatim and not args.drop_verbatim:
                new_reason = "; ".join(x for x in (new_reason, utt.flag_reason) if x)

            if new_flagged != utt.flagged:
                changed.append(
                    f"order {utt.order}: flagged {utt.flagged} → {new_flagged}"
                    f" ({utt.flag_reason or 'none'} → {new_reason or 'none'})"
                )
                utt.flagged  = new_flagged
                # 取消標記時恢復選用；新增標記時取消選用，強制人工裁決
                utt.selected = not new_flagged
            utt.flag_reason = new_reason

        if changed:
            total_changed += len(changed)
            print(f"\n{path.name}:")
            for line in changed:
                print(f"    {line}")
            if args.apply:
                writer.write(transcript, path.name)
                print("    → 已更新")
        else:
            print(f"  無變化：{path.name}")

    print(f"\n共 {total_changed} 句標記有變化。")
    if total_changed and not args.apply:
        print("這是預覽。加上 --apply 才會寫回檔案。")


if __name__ == "__main__":
    main()
