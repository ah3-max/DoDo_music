# D1：`_arrange_music` 死碼 run_ffmpeg 解包崩潰

**日期**：2026-06-07
**影響**：S-016 音樂編排階段（stage 4 後半）；任何真實執行 `_arrange_music` 的路徑必崩

---

## 發生什麼錯

`orchestrator/services/music.py` 的 `_arrange_music` 函式在取 anchor 時長時，
先呼叫了一次 `run_ffmpeg`（-f null -），並以 3 個變數解包回傳值：

```python
rc, stdout, _ = await run_ffmpeg("-i", anchor_path, "-f", "null", "-", timeout=60.0)
```

但 `run_ffmpeg` 回傳型別是 `tuple[int, str]`（2-tuple），解包立即 `ValueError: not enough values to unpack`。

此錯在文件審查（docs/2026-06-07_sprint1-S013-018 施作清單）中被標為 D1 🔴。

---

## 嘗試與根因

這段 `run_ffmpeg` 的結果從未被使用——緊接著就被下一行 `run_ffprobe` 的結果覆蓋，
且 `run_ffprobe` 才是正確取時長的做法（`-show_format` 輸出 JSON duration 欄位）。

推測原因：開發時先寫了 ffmpeg -f null 探測方式（非標準做法），
後來補上正確的 ffprobe 呼叫，但忘記移除舊的 ffmpeg 段落。
加上一直沒有真實 seed/ComfyUI 跑到這一段，因此崩潰被掩蓋。

另外，`run_ffprobe` 原本是在函式內 inline import，
而非頂層 import，也是同次遺留的不一致。

---

## 修正

1. 刪除 `_arrange_music` 內的死碼 `run_ffmpeg` 呼叫（原 287–291 行）
2. 將 inline `from orchestrator.utils import run_ffprobe` 移到頂層 import（line 38）

diff 最小、無邏輯變動。

---

## 日後如何維護/避免重演

- `run_ffmpeg` 回傳 2-tuple、`run_ffprobe` 回傳 3-tuple，兩者簽名不同；
  寫測試時 mock patch 點也不同（ffprobe 在 music.py 內 import，需 patch `orchestrator.services.music.run_ffprobe`）。
- 施作清單 §A 的 B1 mock-ComfyUI 整合測試應覆蓋 `_arrange_music`，
  確保 anchor_dur 能正確解析，若日後改動回傳型別可立即發現。
- 任何新增 ffmpeg/ffprobe 呼叫，一律對照 `utils.py` 簽名確認 tuple 長度再解包。
