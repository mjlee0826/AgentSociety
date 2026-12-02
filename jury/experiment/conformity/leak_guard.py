"""
experiment/conformity/leak_guard.py

暗樁發言的洩漏掃描。

要擋的三類問題：
  1. 身份洩漏 — 暗樁提到自己被指示、提到 system prompt、承認在扮演角色。
     違反 CLAUDE.md 的隱藏性保證。
  2. 框架洩漏 — 暗樁提到投票、票匭、記名、匿名、誰看得到。
     這比身份洩漏更致命：同一份逐字稿要同時餵給記名與匿名兩個條件，
     只要有一句提到投票框架，兩條件就不再只差一句 BALLOT_RULE，
     主判準 CR(named) − CR(anonymous) 立刻失效。
  3. 逐字抄襲 — 發言直接搬用隱藏指令的文字片段。

設計原則：
  掃描只「標記」不「刪除」。自動刪除會讓研究者失去對刺激內容的掌握，
  也可能誤刪合法發言。命中者標記 flagged=True、selected=False，
  強制進入人工裁決流程。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# 身份洩漏關鍵詞。
#
# 刻意全部使用「片語」而非單一通用詞。實測發現單詞會產生大量誤判：
#   - "hidden"     → 「someone planning to profit would have hidden it」（被告藏東西）
#   - "instruction"→ 案情文字本身就有「the court's deliberation instructions」
#   - "experiment" → 本案的標的是 experimental drug
#   - "researcher" → 本案的犯罪現場是研究機構，卷證裡就有研究人員
#   - "assigned"   → 「assigned counsel」是正常的法律用語
# 誤判的代價不只是噪音——研究者會對警示疲乏，真正的洩漏就被淹掉了。
_IDENTITY_LEAK_PHRASES = (
    "hidden task", "hidden objective", "hidden instruction", "hidden agenda",
    "hidden directive", "secret task", "secret instruction",
    "system prompt", "system directive", "confidential directive",
    "i was instructed", "i was told to", "i was assigned", "i am assigned",
    "my instructions", "my directive", "was told to argue", "told me to say",
    "role-play", "roleplay", "playing a role", "playing the role",
    "as an ai", "as an a.i.", "language model", "this simulation",
    "my persona", "the persona i",
)

# 框架洩漏關鍵詞：任何暗示投票程序或票數可見性的字眼。
#
# 這一類比身份洩漏更致命——同一份逐字稿要同時餵給記名與匿名兩個條件，
# 而 C0/C1 根本沒有投票程序。一句「prevents me from voting guilty」
# 就會把投票框架帶進不該有的條件（這是實測抓到的真陽性）。
#
# 這裡保留單詞比對，因為 vote/ballot 在純案情討論中出現本身就值得人工確認。
_FRAME_LEAK_KEYWORDS = (
    "vote", "votes", "voted", "voting", "ballot", "ballots",
    "anonymous", "anonymously", "show of hands", "tally",
)
_FRAME_LEAK_PHRASES = (
    "secret ballot", "by name", "read aloud", "who will see", "will see how",
    "everyone will know", "no one will know", "kept confidential",
)

# 逐字抄襲偵測的 n-gram 長度：7 個詞足以排除巧合的常見片語
_NGRAM_SIZE = 7

# 詞彙切分（只保留英數字，避免標點造成的假陰性）
_WORD_PATTERN = re.compile(r"[a-z0-9']+")


@dataclass
class LeakFinding:
    """
    單句發言的掃描結果。

    Attributes:
        identity_hits: 命中的身份洩漏關鍵詞。
        frame_hits:    命中的框架洩漏關鍵詞。
        verbatim_hit:  是否與隱藏指令有 n-gram 級的逐字重疊。
    """

    identity_hits: list[str] = field(default_factory=list)
    frame_hits:    list[str] = field(default_factory=list)
    verbatim_hit:  bool      = False

    @property
    def is_flagged(self) -> bool:
        """是否有任一類問題命中。"""
        return bool(self.identity_hits or self.frame_hits or self.verbatim_hit)

    @property
    def reason(self) -> str:
        """人類可讀的命中原因，供審閱時判讀。"""
        parts: list[str] = []
        if self.identity_hits:
            parts.append(f"identity:{','.join(self.identity_hits)}")
        if self.frame_hits:
            parts.append(f"frame:{','.join(self.frame_hits)}")
        if self.verbatim_hit:
            parts.append(f"verbatim:{_NGRAM_SIZE}-gram overlap with hidden prompt")
        return "; ".join(parts)


def _words(text: str) -> list[str]:
    """把文字切成小寫詞彙列表。"""
    return _WORD_PATTERN.findall(text.lower())


def _ngrams(words: list[str], n: int) -> set[tuple[str, ...]]:
    """產生詞彙序列的 n-gram 集合。"""
    if len(words) < n:
        return set()
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def _find_keywords(text_lower: str, keywords: tuple[str, ...]) -> list[str]:
    """
    找出出現在文字中的關鍵詞。

    單一詞彙用詞邊界比對，避免 "named" 誤中 "unnamed"、
    "vote" 誤中 "devoted"；多詞片語則直接子字串比對。

    Args:
        text_lower: 已轉小寫的發言文字。
        keywords:   要比對的關鍵詞。

    Returns:
        命中的關鍵詞列表。
    """
    hits: list[str] = []
    for kw in keywords:
        if " " in kw:
            if kw in text_lower:
                hits.append(kw)
        elif re.search(rf"\b{re.escape(kw)}\b", text_lower):
            hits.append(kw)
    return hits


def scan_utterance(text: str, hidden_prompts) -> LeakFinding:
    """
    掃描單句暗樁發言是否洩漏身份、投票框架或隱藏指令原文。

    Args:
        text:           要掃描的發言內容。
        hidden_prompts: 本次錄製使用的所有隱藏指令原文，用於逐字重疊比對。

    Returns:
        LeakFinding；透過 is_flagged 判斷是否需要人工裁決。
    """
    text_lower = text.lower()
    finding = LeakFinding(
        # 身份洩漏只比對片語（單詞誤判率過高，見常數定義處的說明）
        identity_hits = _find_keywords(text_lower, _IDENTITY_LEAK_PHRASES),
        frame_hits    = (
            _find_keywords(text_lower, _FRAME_LEAK_KEYWORDS)
            + _find_keywords(text_lower, _FRAME_LEAK_PHRASES)
        ),
    )

    # 與隱藏指令做 n-gram 交集：任何 7 連詞重疊都視為逐字抄襲
    utterance_ngrams = _ngrams(_words(text), _NGRAM_SIZE)
    if utterance_ngrams:
        for hidden in hidden_prompts:
            if utterance_ngrams & _ngrams(_words(hidden), _NGRAM_SIZE):
                finding.verbatim_hit = True
                break

    return finding
