# 2026-06-07 S-016 `_arrange_music`：`run_ffmpeg` 回傳值被解成 3 元組導致一跑就崩

## 背景
在驗收 S-013~018（生圖/影片/音樂/文案/Dashboard）並撰寫[測試與驗收回填施作清單](../docs/2026-06-07_sprint1-S013-018-測試與驗收回填施作清單.md)時，**讀碼**發現音樂線（`run_music_stage` → `_arrange_music`）一旦真的執行就會崩潰。屬「code-complete 但從未實跑」被掩蓋的缺陷（文件中標為 D1🔴）。

## 1. 發生什麼錯
[`orchestrator/services/music.py`](../orchestrator/services/music.py) `_arrange_music` 開頭原本是：

```python
# 取 anchor 時長
rc, stdout, _ = await run_ffmpeg(          # ← run_ffmpeg 只回 2 值，卻解成 3 個
    "-i", anchor_path, "-f", "null", "-", timeout=60.0,
)
# ffprobe 取時長
from orchestrator.utils import run_ffprobe  # ← run_ffprobe 只在此函式內 local import
rc, stdout, _ = await run_ffprobe(
    "-v", "quiet", "-print_format", "json", "-show_format", anchor_path,
)
```

兩個併發的問題：
1. **型別解包錯配**：[`utils.run_ffmpeg`](../orchestrator/utils.py) 簽名是 `-> tuple[int, str]`（**2 元組** `(rc, stderr)`），但這裡 `rc, stdout, _ =` 想解 **3 個值** → 執行到此即 `ValueError: not enough values to unpack (expected 3, got 2)`。而且這個 `run_ffmpeg("-f","null")` 呼叫本身是**多餘的**——緊接其後的 `run_ffprobe` 才是真正用來取時長的。
2. **潛在 NameError**：`run_ffprobe` 當時只在 `_arrange_music` 內 local import；同檔的 `_mix_audio_video`（音影合成）也呼叫 `run_ffprobe` 但沒有對應 import，一旦執行同樣會 `NameError`。

兩者都落在 stage 4（音樂製作）的**實際執行路徑**上，等於 **S-016 只要真的跑就 100% 失敗**。

**為什麼一直沒被發現**：S-013~016 沒有 routing/workflow 的 seed、也沒有任何整合測試，主迴圈跑到生圖階段就因 `RoutingError` 標 error，根本走不到音樂階段。錯誤被「從未實跑」完全掩蓋。`pytest` 也照樣全綠，因為沒有任何測試 import 或執行 `music.py`。

## 2. 嘗試了哪些方法與結果
**修法（最小範圍）**：
- 刪除多餘且型別錯配的 `run_ffmpeg("-f","null")` 整段（3 行）；保留其後正確的 `run_ffprobe`（3 元組解包正確）。
- 把 `run_ffprobe` 從函式內 local import 提到模組頂層：
  `from orchestrator.utils import parse_llm_json, run_ffmpeg, run_ffprobe`（[music.py:38](../orchestrator/services/music.py)），同時修掉 `_mix_audio_video` 的潛在 NameError。

**驗證結果（皆通過）**：
- `python -c "import orchestrator.services.music"` → import OK、`run_ffprobe` 在模組命名空間。
- `py_compile` 全 service/qc → OK。
- 全專案 grep 確認解包型別一致：`run_ffmpeg` 一律解 2 值 `(rc, err)`、`run_ffprobe` 一律解 3 值 `(rc, stdout, _)`（video.py / music.py / packaging.py 皆無錯配）。
- `pytest -q` → 31 passed（既有測試未被打壞）。

**誠實註記（重要）**：以上全是**靜態驗證**。音樂線**至今仍未被實際執行過一次**（無 seed、無 ComfyUI、無整合測試）。本次只證明「不會再因這兩點崩」與「沒打壞既有東西」，**不等於** `_arrange_music`/`_mix_audio_video` 的 ffmpeg 流程已被證明可正確產出。真正的行為驗證待施作清單的 **B1 mock-ComfyUI 整合測試**。

## 3. 根因與如何避免重演
**根因（由淺到深）**：
1. `utils` 兩個包裝函式回傳元組長度不同（`run_ffmpeg`=2、`run_ffprobe`=3），呼叫端只靠記憶決定「解幾個值」，極易錯配。
2. `run_ffprobe` 散在各函式 local import，缺頂層 import 就 NameError，且不易一眼看出。
3. **最深層**：S-013~016「寫好但從未執行」。靜態錯誤在 happy-path 無從暴露——這正是「✅ 碼 ≠ ✅ 驗」。

**避免重演**：
- **（已做）** 服務層 ffmpeg/ffprobe 一律頂層 import、解包型別固定。
- **（建議，後續維護，不在本次範圍）** 讓 `run_ffmpeg`/`run_ffprobe` 回傳一致的結構（如 `namedtuple(rc, stdout, stderr)`），從根本消除「要解幾個值」的歧義；改動會牽動所有呼叫端，另開最小範圍任務處理。
- **（待做）** 補 B1 mock-ComfyUI 整合測試，把「一跑才炸」這類缺陷擋在 CI；凡「寫好但沒跑過」的階段一律視為未驗收，驗收表以「碼/驗」兩欄分開記錄（見施作清單 §C1）。

## 4. 相關
- 施作清單與 D1~D9 追蹤：[`docs/2026-06-07_sprint1-S013-018-測試與驗收回填施作清單.md`](../docs/2026-06-07_sprint1-S013-018-測試與驗收回填施作清單.md)
- 改動檔：[`orchestrator/services/music.py`](../orchestrator/services/music.py)（`_arrange_music` 刪冗餘 `run_ffmpeg` 行 + 頂層 import `run_ffprobe`）
- 影響範圍：僅 S-016 音樂編排/合成；S-013/S-014（`video.py`）未涉及、未改動。
