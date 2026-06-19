# S-000 端到端 stage 4 — ACE keyscale `value_not_in_list`（音樂候選全被 ComfyUI 擋）

**日期：** 2026-06-19（首次端到端真跑時發現）
**性質：** dev-log（錯誤事後紀錄）
**對應：** S-000 端到端、FR-052（音檔 QC/音樂）、D-042（節點契約映射）、D-005
**關聯：** 完整測試結果見 [docs/2026-06-19_S000-端到端首次真跑紀錄-Sprint1里程碑.md](../docs/2026-06-19_S000-端到端首次真跑紀錄-Sprint1里程碑.md)

---

## 1. 發生什麼錯
首次端到端真跑 **J-0007**：stage 1–3（選材／生圖選圖／Wan 影片）全過，**stage 4 音樂製作的 3 個候選全部被 ComfyUI 回 400 擋下**：

```
POST /prompt failed: 400 prompt_outputs_failed_validation
node_errors: {"4": {"errors": [{"type": "value_not_in_list", ...}]}}
```

node `"4"` = ACE `TextEncodeAceStepAudio1.5`。三候選全失敗 → `run_music_stage` 回 False → job 轉 `error`（`error_reason: "stage 4 handler returned False"`）。

## 2. 做了哪些嘗試與結果
1. **逐欄查 ComfyUI `object_info`**：`tags`=STRING、`bpm`=INT、**`keyscale`=COMBO（受限下拉）**、`lyrics`=STRING。
2. **查這次 DNA 的 key**（DB `dna_script`）：`key = "A Minor"`（大寫 M）、bpm=82。
3. **比對已知合法值**：Step 3 headless 跑通時 keyscale=`"C major"`（小寫 m）合法 → 推斷 `"A Minor"`（大寫 M）不合法。
4. **取合法清單**：ACE `object_info` **沒開放** COMBO 選項（只顯示 `str`）→ 改讀 ComfyUI 節點原始碼 [`comfy_extras/nodes_ace.py:46`](file:///home/aiairdp/ComfyUI/comfy_extras/nodes_ace.py)：
   `keyscale = [f"{root} {quality}" for quality in ["major","minor"] for root in ["C","C#","Db",...,"B"]]` → 共 **34 個**、**quality 一律小寫**。
5. **取捨（需求方拍板）**：A＝keyscale 不映射（留預設）；**B（採用）＝正規化＋清單驗證**（保住調性映射又不炸）。

## 3. 根因與日後維護／避免重演
**根因**：`_build_music_overrides`（S-000 Step 4.5 的 B 案）把**不受控的 LLM 自由文字**（DNA `key`）**直接塞進 ComfyUI 受限 COMBO 欄**。大小寫／格式不符即 `value_not_in_list`。
> **靜默風險**：override 在 Python 構造階段不報錯，要 submit 到 ComfyUI 才被擋 → 整個 prompt 失敗、3 候選全滅。

**修法**（commit 見端到端紀錄）：新增 `_normalize_keyscale`（root 首字母大寫＋quality 小寫＋對照 34 合法清單，對應不到回 `None` → 呼叫端不塞、留 workflow 合法預設）；`bpm` 轉 `int`。+5 單元測。

**避免重演（最重要）**：
1. **換生成模型／固化新 workflow 時，凡要塞 COMBO（受限下拉）欄，一律「正規化＋對照合法清單驗證」才塞，對應不到就留預設——絕不直接塞自由文字／LLM 輸出。** STRING/INT 欄（tags/bpm）相對安全，但 INT 仍要轉型。
2. **COMBO 合法清單的來源是 ComfyUI 節點原始碼**（如 `comfy_extras/nodes_ace.py`），**`object_info` API 不一定開放**（ACE 就只回 `str`）。排查同類錯先去翻節點原始碼。
3. 這類錯的指紋：ComfyUI 回 `prompt_outputs_failed_validation` + `value_not_in_list` + `node_errors` 指向某 node id → 去對該節點的 COMBO 欄與你塞的值。

**驗證**：修正後 **J-0008 端到端全 7 階段通過**（音樂 anchor bpm=144.2、混音成片），停在 upload gate（正確）。
