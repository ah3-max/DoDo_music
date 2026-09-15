# ComfyUI 對同一 workflow 回快取（0 秒回舊檔）— seed 隨機化（2026-09-14）

> 事後正規化於 2026-09-15（交接文件 §3 H-2）。09-14 真跑（J-0016）撞到，當下用 comfy 端無條件蓋 seed 解掉，但那會蓋掉呼叫端指定的 seed → meta 不可信、打壞比測台。這裡改為「呼叫端一律給 seed、comfy 只補缺」。

## 1. 發生什麼錯

音樂階段育成測試（S-021）要為每個入圍候選各生 1 變奏 + 1 延伸，理應互不相同。實測 J-0016 音樂階段**空轉 25 分鐘**：

- ComfyUI log 第一次 `Prompt executed in 17.21 seconds`（真的生成），之後每次都 `Prompt executed in 0.00 seconds` → 回同一個 `s000_ace_00012.mp3`。GPU 使用率 0%、queue 空，但編排器以為還在跑。
- 根因：ComfyUI 對「**完全相同的 workflow JSON**」直接回快取結果——候選/變奏/延伸的 workflow 只有 prompt 些微差異、seed 固定為 0，被判定沒變。
- 連帶讓 WebSocket 失效：prompt 0 秒就「完成」，完成訊息在 ws 連上前就發完，`_ws_wait` 等滿 `self._timeout`（600s）才 fallback polling → 每輪白等 10 分鐘。

## 2. 嘗試了哪些方法與結果

- **09-14 當下**：在 `ComfyClient.submit` 送出前無條件跑 `_randomize_seeds`，把 workflow 所有純數值 `seed`/`noise_seed` 換亂數。破了快取、育成能跑。
- **問題**：這也把「呼叫端明確指定的 seed」一起蓋掉——
  - 比測台（`services/bench.py`，FR-100）靠 `conditions["seed"]` 做「相同條件比對」，被蓋 → 兩模型其實跑不同 seed，比較失準。
  - P2 regenerate（`api/jobs.py`）把 seed 存進 `Asset.meta.seed` 供重現，實際送出的卻是另一個值 → meta 不可信。

## 3. 根因與如何避免重演

- **根因**：破快取的責任放錯層。「要不要每次都變」是**呼叫端語意**（育成要變、比測/重現要固定），不該由 client 一律決定。
- **正規化處置（2026-09-15）**：
  - `ComfyClient.submit(..., randomize_missing_seed=True)`；`_randomize_seeds(workflow, overrides)` 改為**只補 overrides 未指定該節點該欄位的 seed**，呼叫端給了就照用。
  - 音樂三處生成（候選 `run_music_stage`、功能段 `_gen_functional_segment_qc`、家族 `_gen_family_member`）改為呼叫前 `_new_seed()` 亂數 → `_seed_overrides(workflow, seed)` 塞進所有 seed 節點（ACE 有 TextEncode+KSampler 兩處）→ `_merge_overrides` 併入 → 送出，並把 seed 寫進 `Asset.meta.seed`（重生每輪換新 seed 破快取）。
  - 比測台/重現路徑（bench、regenerate）本就在 overrides 指定 seed，現在會被尊重，`meta.seed` = 實際送出值。
- **維護要點**：`_seed_overrides` 靠「欄位名 seed/noise_seed + 純數值」定位，換 music/image 模型若 seed 欄位名不同要更新此清單；連到別節點的 list 形式（`["3",0]`）一律不動。真正該長期解 WebSocket 空等的是 `_ws_wait` 的完成偵測，另列追蹤（交接文件 §10）。
