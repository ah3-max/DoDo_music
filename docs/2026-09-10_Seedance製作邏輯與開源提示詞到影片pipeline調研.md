# Seedance 製作邏輯與開源「提示詞→影片」pipeline 調研（2026-09-10）

> 性質：技術調研／參考（同 [模型選型研究](2026-06-07_模型選型研究-圖片影片音樂.md) 類型）。
> 目的：回答「Seedance 輸入提示詞與媒體後，是否有模型做提示詞優化與一系列 pipeline？市面上有沒有後端邏輯已寫好的開源品可套進本專案 Dashboard？」
> 查證日 2026-09-10；GitHub 星數／授權／最後 push 取自當日 GitHub API。凡「未查到」者直說，不推測。
> 落地結論見 §4；對應實作規劃另見 [Sprint2-B軌與缺口補丁計畫 §8 P7](2026-09-10_Sprint2-B軌與缺口補丁-優化補丁計畫.md)。

---

## 1. Seedance（ByteDance）的製作邏輯

### 1.1 輸入
| 版本 | 文字 | 圖片 | 影片 | 音訊 | 備註 |
|---|---|---|---|---|---|
| 1.0 pro/lite（2025-06） | ✅ | 首幀；lite-i2v 另有 `last_frame`、`reference_image` | ✗ | ✗ | T2V/I2V 同模型聯合訓練，原生多鏡頭 |
| 1.5 pro（2025-12） | ✅ | 首/尾幀 | ✗ | 不吃輸入，但原生**生成**同步音訊 | Dual-Branch DiT |
| 2.0（2026-02；API 2026-04） | ✅ | ≤9 張 | ≤3 支（2-15s） | ≤3 段 | 提示詞內 `@圖片1/@視頻1/@音頻1` 綁素材；4-15s；480p/720p |
| 2.5（Dreamina，2026-06） | ✅ | 合計 ≤50 個多模態輸入 | ✅ | ✅ | 4-30s、最高 4K |

### 1.2 提示詞優化（PE）— **有，且是訓練出來的獨立模型**
- 1.0 技術報告 §2.4：基底 **Qwen2.5-14B**，SFT（使用者提示詞→dense caption 配對）→ RL（DPO+LoRA 修幻覺）。
- **I2V 與 T2V 分開訓練**（「user prompt styles 不同」）。輸出＝訓練 caption 格式（動作＋運鏡＋主體/場景靜態特徵）。
- **對外不可關**：火山方舟／BytePlus／fal.ai／第三方鏡像 schema 皆無 `prompt_extend` 類參數（查證後未發現，非官方否定）。
- 1.5／2.0 報告偏評測，未再描述 PE。

### 1.3 Pipeline 分段
```
prompt（可含 --ratio/--duration 尾綴）＋素材(@圖片n / 首尾幀)
 → ① PE 改寫：Qwen2.5-14B(SFT+DPO) → dense caption（I2V/T2V 兩套）
 → ② 文字編碼：微調 decoder-only LLM
 → ③ DiT 生成(480p)：時間因果 VAE；MMDiT；MM-RoPE 文字/視覺 token 交錯＝原生多鏡頭
       （訓練時每鏡頭自己的 caption）；I2V/首尾幀＝channel concat 乾淨幀+mask
 → ④ Diffusion Refiner 級聯升頻 480p→720p/1080p
 → ⑤ (1.5+) 音訊分支同步生成
 → ⑥ Dreamina 產品層後製：Upscale(4K)、Interpolation(24→30/60fps)、Soundtrack、Consistency Refinement
```
- **多鏡頭不是獨立 storyboard planner**：使用者在 prompt 寫「鏡頭1/鏡頭2」或時間碼，模型端靠 MM-RoPE 消化；官方建議「一鏡頭一主運鏡」。
- 三個 reward model：VLM 基礎、光流運動、關鍵幀美學。蒸餾 4×（TSCD+RayFlow）。

### 1.4 API 形態（火山方舟 Ark）
- `POST /api/v3/contents/generations/tasks` → `{id}`；`GET /tasks/{id}` 輪詢，`status ∈ queued|running|succeeded|failed|cancelled|expired`。
- body：`model`、`content[]{type: text|image_url|video_url|audio_url, role: first_frame|last_frame|reference_image|reference_video|reference_audio}`、`resolution`、`ratio`（含 `adaptive`）、`duration`（`-1`＝模型自選）、`seed`（-1 隨機）、`camera_fixed`、`watermark`、`generate_audio`、**`return_last_frame`**（尾幀 PNG，可直接當下一段首幀）、`callback_url`。
- 成功回 `content.video_url`（**24h 過期，須立即取回落地**）、`last_frame_url`、`usage.completion_tokens`。
- 來源：arXiv 2506.09113（1.0）、2512.13507（1.5）、2604.14148（2.0）；volcengine.com/docs/82379/1520757、1521309；Zenlayer 鏡像參數表；fal.ai schema。

---

## 2. 開源「提示詞→影片」pipeline／平台比較

### 2.1 生成／多鏡頭型（模型官方 repo 自帶 pipeline）
| 專案 | ★ | 授權 | REST API | 提示詞優化（LLM） | 風格預設 | 首尾幀/循環 | ComfyUI 驅動 | 最後 push |
|---|---|---|---|---|---|---|---|---|
| Wan2.2 | 17.5k | Apache-2.0 | ✗ | ✅ `prompt_extend.py`：DashScope qwen 或本地 Qwen2.5；**T2V/I2V/空提示 I2V 三套** | ✗ | FLF2V；「同圖當首尾幀」＝循環 | ✅ 官方 | 2026-03 |
| HunyuanVideo / 1.5 | 12.5k / 4.5k | Tencent community | ✗ | ✅ 1.5：Qwen3 經 **OpenAI-compatible base_url**，`--rewrite false` 可關 | ✗ | I2V；1.5 含 SR | ✅ | 2026-06 / 04 |
| SkyReels-V2 / V3 | 7.5k / 562 | 自訂 | ✗ | ✅ V2 本地 Qwen2.5-32B（只 T2V） | ✗ | **Diffusion Forcing 無限長**、影片延伸；V3 R2V | 社群 | 2026-01 |
| LTX-Video / LTX-2 | 10.9k / 9.4k | Apache-2.0 / 自訂 | ✗ | ✅ Florence-2 + Llama-3.2-3B，T2V/I2V 兩套 | ✗ | 條件幀 | ✅ 官方節點 | 2026-01 / 08 |
| FramePack | 17.2k | Apache-2.0 | ✗ | ✗ | ✗ | I2V 60s+/6GB；尾幀靠 fork | 社群 | 2025-10 |
| Open-Sora 2.0 | 29.8k | Apache-2.0 | ✗ | ✅ `--refine-prompt`（OpenAI） | ✗ | I2V | ✗ | 2026-04 |
| Open-Sora-Plan | 12.2k | MIT | ✗ | ✅ 自訓 LLaMA-3.1 refiner | ✗ | I2V | ✗ | 2026-03 |
| CogVideoX | 13.0k | Apache-2.0 | ✗ | ✅ glm-4-plus/gpt-4o few-shot；I2V 禁運鏡切換 | ✗ | I2V | 社群 | 2025-11 |
| StoryDiffusion | 6.5k | Apache-2.0 | ✗ | ✗ | ✗ | 影片程式碼未釋出 | ✗ | 2024-09 停更 |
| MoneyPrinterTurbo | 122k | MIT | ✅ **FastAPI** Swagger | ✅ 12+ LLM 含 OpenAI-compatible | 字幕/畫幅 | ✗（素材庫/AI 影片含火山 Seedance） | ✗ | 2026-09 |
| ShortGPT | 7.9k | MIT | ✗ | ✅ OpenAI | ✗ | ✗ | ✗ | 2025-02 停更 |

### 2.2 編排／伺服器型
| 專案 | ★ | 授權 | REST API | 提示詞優化 | 風格預設/範本 | ComfyUI 驅動 | 最後 push |
|---|---|---|---|---|---|---|---|
| ComfyUI | 132k | GPL-3.0 | ✅ `/prompt`、`/history/{id}`、`/view`、`/upload/image`、`/ws` | 靠節點 | workflow_templates | — | 2026-09 |
| ViewComfy | 668 | AGPL-3.0 | ✅ 非同步 job + WS log | ✗ | 每 workflow 一表單 | ✅ | 2026-03 |
| ComfyDeploy | 1.5k | AGPL-3.0 | ✅ 版本化 API | ✗ | `ComfyUIDeployExternalText/Image/Number` 輸入節點 | ✅ | 2025-11 |
| Krita AI Diffusion | 10.6k | GPL-3.0 | ✗ | ✗ | ✅ **Style 檔**（checkpoint/LoRA/sampler/prompt 範本）+ 占位節點 | ✅ | 2026-08 |
| InvokeAI | 28.2k | Apache-2.0 | ✅ | ✅ 本地 Qwen2.5-1.5B「Expand Prompt」 | ✅ | ✗ | 2026-09 |
| SD.Next | 7.3k | Apache-2.0 | ✅ | ✅ 本地 Gemma-3/Qwen-2.5，可自訂 system prompt（只本地） | ✅ | ✗ | 2026-09 |
| Fooocus | 53k | GPL-3.0 | ✗ | ✅ GPT-2 標籤擴充 | ✅ `sdxl_styles` JSON | ✗ | 2025-12 |
| comfyui_LLM_party | 2.4k | AGPL-3.0 | ✅ | ✅ OpenAI-compatible/Ollama | persona | ✅ | 2026-07 |
| FastVideo / xDiT / diffusers | 4.4k / 2.7k / 34.5k | Apache-2.0 | 部分 | ✗ | ✗ | 部分 | 2026-09 |

---

## 3. 可復用的 prompt enhancer 實作（重點）
| 實作 | 模型 | T2V/I2V 分開 | 輸出運鏡 | 負向詞 | 約束 | 換 LM Studio（OpenAI 相容） |
|---|---|---|---|---|---|---|
| **Wan2.2 `wan/utils/prompt_extend.py` + `system_prompt.py`** | DashScope 或本地 Qwen2.5(-VL) | ✅ 三套（T2V／I2V 有字／I2V 空字） | ✅ I2V「保留並強調運鏡」 | ✗ | T2V 60-200 字；I2V ≤100 字、只寫動態；輸出英文 | 需自寫 `PromptExpander` 子類改 openai client |
| **HunyuanVideo-1.5 `hyvideo/utils/rewrite/`** | Qwen3 vLLM | ✅ t2v_prompt.py（6 步、字數預算）／i2v_prompt.py（**禁止新增使用者未給的運鏡與光影**） | T2V ✅／I2V 只保留使用者給的 | ✗ | 只輸出最終提示詞 | **直接可用**：`clients.py` 用 `openai.OpenAI(base_url=…)`、圖轉 base64、剝 `<think>`、指數退避 |
| **SkyReels-V2 `prompt_enhancer.py`** | 本地 Qwen2.5-32B | ✗（T2V） | ✅ 固定六段：shot type→主體→動態元素→構圖→光線→camera motion | ✗ | 無硬限 | system prompt 可搬；SkyCaptioner 結構化欄位可當 DNA schema |
| LTX-Video `prompt_enhance_utils.py` | Florence-2 + Llama-3.2-3B | ✅ 兩套；「與文字矛盾時以圖為準」 | 隱含 | ✗ | 150 字、直接以動作開頭 | transformers 直載；prompt 可搬 |
| CogVideoX `convert_demo.py` | glm-4-plus/gpt-4o | ✅ | I2V 明禁鏡頭切換 | ✗ | few-shot | openai client，補 base_url 一行 |
| Fooocus `expansion.py` | GPT-2 | ✗ | ✗ | ✗ | 75-token 標籤補滿 | 不適用（純圖像標籤、CC-BY-NC） |
| ComfyUI 節點：Local_LLM_Prompt_Enhancer（45★、非商用）、comfyui-llm-toolkit（IF_AI_tools 繼任）、comfyui-openai-llm（MIT） | LM Studio/Ollama | 部分 | 部分 | 部分 | — | ✅ 原生 |

**共同觀察**：沒有任何官方 enhancer 輸出負向詞；負向詞一律由範本層附加固定字串。

---

## 4. 對本專案最值得借用的（結論）
1. **借 Seedance「PE 是獨立前置階段、I2V 與 T2V 兩套」**：在角色登錄表新增 `prompt_enhancer_t2v` / `prompt_enhancer_i2v` 兩個 LLM 角色，走既有 `clients/llm.chat(role, …)` 打 LM Studio。**不需新框架**。
2. **system prompt 拼裝三份現成範本**：Wan2.2 I2V（只寫動態、保留運鏡、≤100 字）＋ HunyuanVideo-1.5 I2V（禁止新增使用者未給的運鏡／光影，正對應 D-022「小幅運鏡、構圖固定、元素可循環」）＋ SkyReels-V2 六段結構。**負向詞由路由表/風格預設層以固定字串附加，不讓 LLM 生。**
3. **程式碼層可直接參考 HunyuanVideo-1.5 `clients.py`**：唯一「OpenAI 相容 + I2V 圖輸入 + 重試」的官方實作；本專案 `clients/llm.py` 已有 images 參數，只需補 `<think>` 剝除。
4. **借 Seedance API 任務形態校對 `/api/jobs`**：`return_last_frame`（尾幀餵下一段首幀＝本專案首尾幀接縫需求）、`duration=-1`／`seed=-1` 語意、「產物 URL 過期→立即取回落地」（呼應 D-030）。
5. **不要引入 ViewComfy／ComfyDeploy**（AGPL、Next.js+Postgres，與 FastAPI 編排器重複）；只借 ComfyDeploy「External 輸入節點」思路：workflow JSON 用固定節點 title 當占位，路由表只改 JSON 不改主流程（D-005）。
6. **循環/首尾幀**：Wan2.2 FLF2V「同一張圖作首尾幀」是社群已驗證做法（本專案 `wan_flf2v.json` 已採）；SkyReels-V2 Diffusion Forcing 為長片延伸備選（64GB+、自訂授權，列觀察）。
7. **風格預設**：Krita AI style 檔／Fooocus `sdxl_styles` JSON 是最輕量範本機制 → 映射成本專案「風格 → 路由表 genre + prompt 前後綴 + 負向詞 + 運鏡幅度」一張表，Dashboard 只需 CRUD（對應 FR-082 任務模板 / S-032）。

**一句話**：市面上沒有「後端寫好、直接套進自家 Dashboard」的提示詞→影片產品級 pipeline（有 API 的不是純生成，有生成的沒 API）；但**提示詞優化這一段有現成可搬的 system prompt 與 OpenAI 相容 client**，本專案的 FastAPI + 路由表 + 角色層正好是接它的位置。
