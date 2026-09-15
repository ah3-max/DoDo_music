# LM Studio 思考模型截斷結構化 JSON — reasoning_effort:"none"（2026-09-14）

> 事後正規化於 2026-09-15（交接文件 §3 H-3）。09-14 真跑（J-0013/J-0014）撞到，當下用 `:1234` 端點猜測 + 寫死關思考解掉；這裡改讀供應商名、可由設定關。

## 1. 發生什麼錯

- **DNA 階段回傳被截斷**（J-0013）：R770 上的 qwen3.8-27b 在 LM Studio 預設 `reasoning=on`。角色（趨勢分析師/製作人/文案）要的是結構化 JSON，但 2048 `max_tokens` 被推理鏈吃掉大半 → JSON 在 ~958 字元處截斷，`parse_llm_json` 失敗（raw 開頭 `{"key":"C major"...` 合法但沒結尾）。DNA 階段整個掛掉。
- 關思考後實測快約 9 倍（1.3s vs 12.3s）且輸出完整。
- **但評審角色不能關**（J-0014）：評審帶 images（vision），關掉思考會回**空字串**（len=0）→「評審回傳非 JSON」→ fail-closed 重生 → selection 停損。

## 2. 嘗試了哪些方法與結果

- `/no_think`：LM Studio 無效。
- `reasoning_effort:"off"`：非法值（合法：none/minimal/low/medium/high/xhigh）。
- **`reasoning_effort:"none"`**：有效。09-14 當下條件寫成「endpoint 含 `:1234` 或 provider name 含 lmstudio，且非帶圖」→ 關思考。

## 3. 根因與如何避免重演

- **根因**：思考型模型對「要完整結構化輸出、不需推理鏈」的呼叫，會把 token 預算耗在思考上。判斷「是不是 LM Studio」不該靠端點埠號猜（`:1234` 只是預設埠，換埠或反代就失準），且應可由設定關閉（不同機器/模型行為不同）。
- **正規化處置（2026-09-15）**：
  - 判斷改讀供應商名：`resolve_role` 回傳新增 `name`，`_call` 用 `"lmstudio" in name.lower()` 判定，**移除 `:1234` 猜測**。env 退回端點（就是 LM Studio）name 標 `lmstudio`。
  - 可關：`system_kv` 鍵 `llm_options.disable_reasoning_for_text`（預設 True），`chat` 呼叫前 `_reasoning_disabled(db)` 讀出後傳入 `_call`；`GET/PUT /api/config/llm` 沿 /qc 樣式供操作者覆寫。
  - 條件維持「只對純文字」：帶 `image_url`/`image` 的訊息一律不關（保護評審）。
  - 測試 test_llm_client.py：純文字關/帶圖不關/開關關不關/非 lmstudio 不關/`_reasoning_disabled` 讀 KV。
- **維護要點**：DB 裡的 LM Studio 供應商**名稱需含「lmstudio」**才會觸發關思考（例：`lmstudio-r770`）；若某天用非思考模型或想保留思考，改 `/api/config/llm` 一處即可，勿回頭在 client 寫死。評審關思考回空字串的行為要一併記得（帶圖不可關）。
