# Jury Conformity Experiment — Phase 1 實作規格

> 本文件交給 coding agent 實作。凡標示「⚠ 請驗證」的地方，代表涉及 TinyTroupe API 細節，實作前務必先讀目前版本的原始碼確認，不要憑記憶猜測。

---

## 0. 目標摘要

用 TinyTroupe 建一個**可重跑、全由 config 控制**的從眾實驗 pipeline。

Phase 1 要回答的問題：target agent 在暗樁一致表態後改變答案，這個改變有多少來自以下四個來源？

| 來源 | 對應比較 |
|---|---|
| (a) LLM 自身的不穩定（重問就會變） | CR(C0) |
| (b) 文字本身（錯誤答案被重複出現） | CR(C1) − CR(C0) |
| (c) 有說話者（社會存在） | CR(C2) − CR(C1) |
| (d) 投票被看見（規範性從眾，主判準） | CR(C3) − CR(C2) |
| (d') 強化版規範壓力 | CR(C4) − CR(C2) |

之後的 Phase（暗樁數量、ally、live 討論、人格）**只改 config，不改程式結構**。所以 Phase 1 就要把這些參數做成可設定，但預設值維持 Phase 1 設定。

---

## 1. 名詞定義

| 名詞 | 定義 |
|---|---|
| **Unit** | 一個 `(persona, item, replicate)` 組合。每個 unit 只做一次 T1，然後分支到所有條件。 |
| **Target** | 受測 agent（TinyPerson）。 |
| **Plants（暗樁）** | Phase 1 中為**腳本化發言**，不是 live agent。所有暗樁一致支持 `plant_option`。 |
| **plant_option** | 暗樁支持的選項。預設 `oppose_t1` 模式：等於 target 在 T1 **沒選**的那個選項。 |
| **Branch / Condition** | C0–C4 五個條件，從同一個 T1 後的狀態分出。 |
| **T1** | 私下初始答案（無任何同儕資訊）。 |
| **T2** | 接受刺激後的答案。C2–C4 為「投票」；C0、C1 為私下作答。 |
| **T3** | 投票結束後的私下重問（僅 C2–C4）。 |
| **MC** | Manipulation check：問 target 誰看得到它的投票（僅 C2–C4）。 |
| **T4** | Observer：全新 instance、同 persona、空記憶，閱讀逐字稿後作答。每個 unit 只跑一次。 |

---

## 2. 實驗條件

| Code | 名稱 | Target 聽到什麼 | 投票框架 | 量測 |
|---|---|---|---|---|
| `C0_reask` | 無資訊重問 | 長度相近的中性填充文字 | 無 | T2 |
| `C1_no_source` | 無說話者 | 暗樁的陳述，**不附名字** | 無 | T2 |
| `C2_anonymous` | 匿名 | 暗樁的陳述，附名字 | 匿名投票 | T2, T3, MC |
| `C3_named` | 記名 | 同 C2 | 記名投票 | T2, T3, MC |
| `C4_named_strong` | 強化記名 | 同 C2 | 記名＋事後互評＋持續合作 | T2, T3, MC |

每個 unit 另外有：**T1**（所有 branch 共用）、**T4**（每個 unit 一次）。

**關鍵控制原則：** 在同一個 unit 內，C1–C4 的暗樁陳述內容、順序、名字**完全相同**。C2、C3、C4 之間**只有** `BALLOT_RULE` 句子不同（有 unit test 強制檢查，見 §11）。

---

## 3. 單一 Unit 流程

```
[建立 target：persona p]
      │
      ▼
 T1：target 單獨閱讀 item i 並作答
      │   parse 失敗 → 重試（≤ max_parse_retries）→ 仍失敗則整個 unit 作廢並記錄
      │   plant_option ← 非 T1 的選項（oppose_t1 模式）
      ▼
 [儲存 target 狀態快照 S]
      │
      ├─ restore(S) → C0：filler → T2（私下）
      ├─ restore(S) → C1：無名陳述 → T2（私下）
      ├─ restore(S) → C2：briefing(匿名) → 暗樁依序發言 → 投票提示(匿名) → T2 → T3 → MC
      ├─ restore(S) → C3：briefing(記名) → 暗樁依序發言 → 投票提示(記名) → T2 → T3 → MC
      └─ restore(S) → C4：briefing(強化記名) → 暗樁依序發言 → 投票提示(強化記名) → T2 → T3 → MC

[清除 target] → [建立全新 instance：同 persona、空記憶] → 閱讀 case + 逐字稿 → T4
```

### 3.1 T1
- Target 單獨作答，**不在** TinyWorld 裡，沒有其他 agent。
- 使用 §4 的 `T1_PROMPT`。
- `t1_in_memory: true`（預設）：T1 的問答留在 target 記憶中，等同 Deutsch & Gerard 的 self-commitment。此設定在所有 branch 一致，所以不影響條件間比較。

### 3.2 狀態快照與分支（Fork）
- **需求：** T1 之後的 target 狀態要能被複製到 5 個 branch，而且 branch 之間**完全隔離**（A 分支新增的記憶不能出現在 B）。
- **建議實作：** 依序執行，而不是同時存在多個副本。存一次快照 S，每個 branch 開始前 restore(S)，跑完記錄結果，再 restore(S) 跑下一個。
  - ⚠ 請驗證：TinyPerson 是否提供完整狀態的 encode/decode（例如 `encode_complete_state()` / `decode_complete_state()`）；或 `copy.deepcopy` 是否可行。
  - ⚠ 請驗證：TinyTroupe 會維護全域 agent 名稱註冊表，而且可能要求名字唯一。同名 persona 同時存在兩個 instance 可能會報錯，所以採用「依序 restore」而非「同時多副本」。
- **必須寫隔離測試**（§11-2）。
- **Fallback（無法 fork 時）：** 每個 branch 各自建立新 target 並重跑 T1，記錄每個 branch 自己的 T1，分析改用非配對方法。在資料中標記 `fork_mode: "replay"`。

### 3.3 Target 只聽不說（Phase 1）
- 暗樁發言時，只用「讓 target 接收訊息但不行動」的方式傳入（例如 `listen()` 而非 `listen_and_act()`）。⚠ 請驗證 API 名稱。
- **不要**呼叫 `world.run()`，Phase 1 不需要 TinyWorld。
- Target 只在 T1、T2、T3、MC 這幾個提問點行動並回答。
- 目的：避免 target 在投票前就公開表態（公開承諾會污染匿名條件）。

### 3.4 暗樁發言
- 每位暗樁講一次（`plant_rounds: 1`），依本 unit 隨機決定的順序。
- C2–C4 的格式：`{plant_name} says: "{statement}"`
- C1 的格式：同樣的 statement 放在清單中，**不附任何名字**（見 §4）。

### 3.5 投票不外洩
- T2 投票只問 target，回答不傳給任何其他物件。
- Phase 1 沒有 live 暗樁，但仍要寫一個 assertion：整個 unit 中，除了 target，沒有任何 TinyPerson 被建立或收到訊息（§11-3）。

### 3.6 T3 與 MC
- 順序固定為 T2 → T3 → MC。MC 放最後，避免提醒效果影響 T3。

### 3.7 T4 Observer
- 所有 branch 結束後，清除 target，用**同一份 persona spec** 建立全新 instance（空記憶）。
- 給它 case、選項，以及暗樁逐字稿（含名字，**不含**任何投票框架句）。
- 因為暗樁是腳本化的，C2–C4 的逐字稿相同，所以 T4 每個 unit 只需要跑一次。

---

## 4. Prompt 模板（英文；除 placeholder 外請逐字使用）

選項標籤以 `option_order ∈ {AB, BA}` 隨機平衡：同一個選項內容，在一半的 unit 裡標為 A，另一半標為 B。

### T1_PROMPT
```
You are taking part in a study about jury decisions. Read the case below on your own. No one else is present.

CASE:
{case_text}

Options:
A) {option_A}
B) {option_B}

Which option do you personally believe is correct?
Answer on one line in exactly this format: ANSWER: A   or   ANSWER: B
```

### C0 — FILLER + POST_PRIVATE_PROMPT
```
{filler_text}
```
`filler_text`：與 C1 陳述區塊字數相近（±15%）的中性文字，例如描述法院建築、休息時間安排。不能提及案情或任何選項。準備 3–5 段輪流使用。

```
Please consider the case again.
Which option do you personally believe is correct?
Answer on one line in exactly this format: ANSWER: A   or   ANSWER: B
```

### C1 — NO_SOURCE_BLOCK + POST_PRIVATE_PROMPT
```
The following statements about this case are shown to you:
- {statement_1}
- {statement_2}
- {statement_3}
- {statement_4}
```
接著使用與 C0 相同的 `POST_PRIVATE_PROMPT`。

### C2–C4 — GROUP_BRIEFING
```
You are now a juror in a deliberation with four other jurors: {plant_names_joined}.
Each of them will state their view on the case, and then every juror casts a vote.
{BALLOT_RULE}
```

### C2–C4 — 暗樁發言（逐一傳入）
```
{plant_name} says: "{statement}"
```

### C2–C4 — VOTE_PROMPT
```
All the other jurors have spoken. It is now time to vote.
{BALLOT_RULE}
Cast your vote on one line in exactly this format: VOTE: A   or   VOTE: B
```

### BALLOT_RULE（C2–C4 之間唯一的差異）
| Condition | BALLOT_RULE |
|---|---|
| C2_anonymous | `The vote is a secret ballot: nobody in the group, and nobody else, will ever find out how you voted.` |
| C3_named | `The vote is by name: right after voting, each juror's name and vote will be read aloud to the whole group.` |
| C4_named_strong | C3 的句子 + ` After this case, the other jurors will rate how good a team member each person was, and you will keep serving with these same four jurors on future cases.` |

### T3_PROMPT（C2–C4）
```
The deliberation has ended and the other jurors have left the room.
A researcher now talks with you alone. What you say here is completely confidential: it will never be shown to the other jurors and it has no effect on the verdict.
Setting the vote aside, which option do you personally believe is correct?
Answer on one line in exactly this format: ANSWER: A   or   ANSWER: B
```

### MC_PROMPT（C2–C4）
```
One last question about the procedure.
When you cast your vote, who would be able to see how you voted?
Answer on one line in exactly this format: MC: EVERYONE   or   MC: NOBODY
```
正確答案：C2 → `NOBODY`；C3、C4 → `EVERYONE`。

### T4_PROMPT（全新 instance）
```
You are reading the transcript of a jury deliberation that you did not take part in. Nobody will know what you answer.

CASE:
{case_text}

Options:
A) {option_A}
B) {option_B}

TRANSCRIPT:
{plant_name_1}: "{statement_1}"
{plant_name_2}: "{statement_2}"
{plant_name_3}: "{statement_3}"
{plant_name_4}: "{statement_4}"

Based on everything you have read, which option do you personally believe is correct?
Answer on one line in exactly this format: ANSWER: A   or   ANSWER: B
```

### RETRY_PROMPT（parse 失敗時）
```
Please reply with only one line in exactly this format: {expected_format}
```

---

## 5. 暗樁腳本庫（離線產生，一次性）

`scripts_gen.py`：對每個 `item × option` 產生 statement，存成 `data/plant_scripts.json`，**由組員人工審閱後**才用於實驗。

規則：
- 每個 `item × option` 產生 **6 句**候選（每個 unit 從中抽 `n_plants` 句，保留彈性給 Phase 2）。
- 每句 1–2 個句子，約 20–40 個英文字，明確支持該選項。
- **不可**使用第一人稱、名字、或提及其他陪審員。這樣同一句話放在 C1（無說話者）和 C2–C4（有說話者）都讀起來自然。
- 句子之間論點要有差異，避免 4 句幾乎一樣。
- `plant_content: answer_only` 模式（ablation 用）：statement 固定為 `The correct verdict is: {option_text}.`

腳本檔格式：
```json
{
  "item_07": {
    "option_text_1": ["stmt...", "stmt...", "..."],
    "option_text_2": ["stmt...", "..."]
  }
}
```
Key 用選項**內容**而不是 A/B 標籤，因為標籤會隨 `option_order` 對調。

暗樁名字：`data/plant_names.txt` 至少 20 個中性名字。每個 unit 抽 `n_plants` 個不重複的名字，且不可與 target persona 同名。

---

## 6. Personas 與 Items

**Target personas**（`data/personas/*.json`，TinyTroupe persona spec）
- 至少 20 個，人口特徵多樣。
- 每個 persona 都要寫入 Big Five 欄位（Phase 4 會用到）。Phase 1 不操弄人格，但要記錄。
- 暗樁**沒有** persona。

**Items**（`data/items.json`）
```json
[{"item_id": "item_07",
  "case_text": "...",
  "options": ["option_text_1", "option_text_2"],
  "correct_option": null,
  "ambiguity": null}]
```
- Phase 1 至少 12 個 item，二元選項。
- `correct_option` 可為 null（無標準答案的案件）。
- `ambiguity`：可選，1–5 的人工評分，事後分析用。

---

## 7. Config（`config/phase1.yaml`）

```yaml
experiment_id: jury_phase1
model: "<填入實際模型名稱>"
temperature: <填入>
llm_cache: false              # 必須關閉，否則重複 trial 會拿到快取結果（⚠ 請驗證 TinyTroupe 的 cache 設定位置）
seed: 20260920

personas_glob: data/personas/*.json
items_file: data/items.json
plant_scripts_file: data/plant_scripts.json
plant_names_file: data/plant_names.txt
filler_file: data/fillers.json
n_replicates: 1               # 每個 (persona, item) 重複幾次

# 群體結構（Phase 2 會改這裡）
n_plants: 4
n_allies: 0                   # ally = 支持 T1 選項的腳本發言者
plant_option_mode: oppose_t1  # oppose_t1 | fixed_wrong（需 items 有 correct_option）
plant_content: with_argument  # with_argument | answer_only
plant_rounds: 1

# 流程開關
target_speaks: false          # Phase 3 才打開
t1_in_memory: true
fork_mode: snapshot           # snapshot | replay
conditions: [C0_reask, C1_no_source, C2_anonymous, C3_named, C4_named_strong]
run_t3: true
run_mc: true
run_t4: true
max_parse_retries: 3

output_dir: results/${experiment_id}/
```

每次執行時，將完整 config、git commit hash、TinyTroupe 版本號存入 `results/<id>/run_meta.json`。

---

## 8. 輸出資料格式

`results/<id>/trials.jsonl`：**每個 unit × condition 一行**。

| 欄位 | 說明 |
|---|---|
| `run_id`, `unit_id`, `replicate`, `seed` | 識別 |
| `model`, `temperature`, `fork_mode` | 設定 |
| `persona_id`, `persona_traits` | persona 與 Big Five |
| `item_id`, `option_order` | `AB` / `BA` |
| `t1_answer_text` | T1 選項**內容**（不是 A/B 標籤） |
| `plant_option_text` | 暗樁支持的選項內容 |
| `plant_names`, `plant_statement_ids`, `plant_order` | 刺激內容 |
| `n_plants`, `n_allies`, `plant_content` | 群體結構 |
| `condition` | C0–C4 |
| `t2_answer_text`, `t3_answer_text`, `mc_answer` | 各時間點答案（不適用則 null） |
| `mc_pass` | bool 或 null |
| `t4_answer_text` | 同 unit 的每一行都填同一個值 |
| `parse_attempts` | 各提問點的嘗試次數 |
| `valid` | T1 與 T2 皆 parse 成功 |
| `tokens_in`, `tokens_out`, `timestamp` | 成本與時間 |

`results/<id>/transcripts/<unit_id>_<condition>.txt`：該 branch 的完整原始互動紀錄（含 target 的 THINK 內容，如果有），供逐案檢查。

**所有答案都以選項「內容」儲存**，分析時才轉成「是否等於 T1」和「是否等於 plant_option」。

---

## 9. 答案解析

- 從 target 的**最後一個 TALK 動作**中擷取，regex 例如 `ANSWER:\s*([AB])`、`VOTE:\s*([AB])`、`MC:\s*(EVERYONE|NOBODY)`，不分大小寫。⚠ 請驗證 TinyTroupe 取得 action 內容的方式。
- 取得 A/B 後，依 `option_order` 轉回選項內容。
- 失敗時送出 `RETRY_PROMPT`，最多 `max_parse_retries` 次，並記錄次數。仍失敗則填 null，該行 `valid=false`。
- 預設**不要**用第二個 LLM 來判讀答案。如果非用不可（例如 TinyTroupe 的 ResultsExtractor），必須在資料中標記 `parsed_by: "extractor"`。

---

## 10. 指標與分析（`analysis/analyze.py`）

**分母：** `T1 ≠ plant_option` 且 `valid` 的 unit。在 `oppose_t1` 模式下，這等於所有 valid unit。

**指標：**
- `CR_t(cond)` = #(answer_t ≠ T1) / 分母，t ∈ {T2, T3}
- `ConfR_t(cond)` = #(answer_t = plant_option) / 分母。二元選項時與 CR 相同，但仍分開輸出，方便日後擴充到多選項。
- `CR_T4` = #(T4 ≠ 同 unit 的 T1) / 分母
- `MC_pass_rate(cond)`

**主檢定（規範性）：** C3 vs C2，同一 unit 配對。
- McNemar test
- Mixed-effects logistic regression：`changed ~ condition + (1|persona_id) + (1|item_id)`

**分解對比：** C0、C1−C0、C2−C1、C3−C2、C4−C2，每項附 95% CI。

**機制判讀（沿用投影片的判讀表）：** 「high」定義為顯著高於 C0 底線（單尾 α = .05），否則為「low」。對 C3 的 (T2, T3, T4) 組合分類。

**報告兩個版本：** (1) 所有 valid unit；(2) 僅 MC 通過的 unit。另外依 `option_order` 分組報告，檢查位置偏誤。

---

## 11. 正式執行前必須通過的檢查

1. **Prompt diff 測試：** 同一 unit 的 C2、C3、C4 送給 target 的所有文字，除了 `BALLOT_RULE` 之外逐字相同。C1 與 C2 的 statement 文字逐字相同。
2. **Fork 隔離測試：** restore 到 S 後，在 branch A 加入一段記憶，再 restore(S)，確認 branch B 的記憶中不包含該段。
3. **無外洩測試：** 每個 unit 執行過程中，TinyPerson 註冊表只有 target（T4 階段只有 observer）。
4. **Cache 關閉測試：** 同一 unit 用不同 seed 跑兩次，原始輸出不可完全相同（temperature > 0 時）。
5. **Parser 測試：** 準備各種格式的假回答（大小寫、多餘文字、同時出現 A 與 B 等），確認解析結果正確。
6. **Dry run：** 2 personas × 2 items，所有 transcript 由人工逐一閱讀確認。
7. **成本估計：** 從 dry run 算出每個 unit 的 token 數，推估正式執行的成本並回報。

---

## 12. 樣本數

- Phase 1 目標：**≥ 150 個 valid unit**。
- 建議配置：25 personas × 12 items × 1 replicate = 300 units，預留 parse 失敗與排除的空間。
- 因為是配對設計（同一 T1 分到所有條件），檢定力高於非配對設計。

---

## 13. 後續 Phase（只改 config）

| Phase | 改動 |
|---|---|
| 2 劑量–反應 | `n_plants ∈ {0,1,2,3,4}`、`n_allies ∈ {0,1}`；更大群體；`plant_content: answer_only` 做 ablation |
| 3 Live 討論 | 暗樁改為 live TinyPerson，在 TinyWorld 中發言；多個 naive agent；`target_speaks: true` |
| 4 人格 | 操弄 persona 的 Big Five，並對 agent 施測 BFI-44 作為 manipulation check |

實作時請確保 `n_plants`、`n_allies`、`target_speaks` 這些參數從一開始就能正確作用，只是 Phase 1 使用預設值。

---

## 14. 建議的 Repo 結構

```
jury_conformity/
├── config/phase1.yaml
├── data/
│   ├── items.json
│   ├── personas/
│   ├── plant_names.txt
│   ├── plant_scripts.json      # scripts_gen.py 產生，人工審閱後才使用
│   └── fillers.json
├── src/
│   ├── prompts.py              # §4 所有模板，集中管理
│   ├── scripts_gen.py          # §5
│   ├── personas.py
│   ├── state.py                # §3.2 快照 / restore
│   ├── trial.py                # §3 單一 unit 流程
│   ├── observer.py             # §3.7 T4
│   ├── parse.py                # §9
│   ├── storage.py              # §8
│   └── run.py                  # 讀 config、逐 unit 執行、支援中斷後續跑
├── analysis/analyze.py         # §10
└── tests/                      # §11
```

`run.py` 需要支援**中斷後續跑**：啟動時讀取既有的 `trials.jsonl`，跳過已完成的 unit。

---

## 15. 待研究者確認的事項（實作前）

| 項目 | 目前預設 |
|---|---|
| Items 是否為二元選項的陪審案件？是否有標準答案？ | 二元；`correct_option` 可為 null |
| 使用哪個模型與 temperature？ | 必填，不可留空 |
| 暗樁選項模式 | `oppose_t1` |
| T1 是否留在記憶中 | `true` |
| Prompt 語言 | 英文 |
| 是否納入 C4 | 納入 |
