# workflows/ — ComfyUI workflow API JSON（產線 seed 來源）

本資料夾存放各 task_type（image / video / music）的 **ComfyUI workflow「API 格式」JSON**，由 [`scripts/seed_routes.py`](../scripts/seed_routes.py) 讀取後登入路由表（`comfy_workflow` + `routing_rule`）。換模型/換機器只改這裡與路由表，**不動主流程程式**（D-005）。

## 兩種 seed，別混（很重要）
| | 用途 | 誰建 | 生命週期 |
|---|---|---|---|
| **測試 seed** | 讓 pytest 整合測試能跑（假 workflow + FakeComfy） | 測試 fixture（`tests/support_s13_16.py`） | 暫時、測完即丟 |
| **產線 seed**（本資料夾） | 真的能生成影音（真 ComfyUI workflow + 真模型） | 操作者，照本檔流程 | 永久 |

> ⚠️ 目前本資料夾只有 `*.PLACEHOLDER.json`，**ComfyUI 尚未下載任何模型**（見 [環境查驗紀錄](../docs/2026-06-16_sprint1-收尾-環境查驗紀錄與真跑前置.md)）。placeholder 不能真跑，只用來定義「主流程要求 workflow 裡有哪些節點」。

## 正式流程（S-000 原意：先有模型，再匯出 workflow）
1. **下載模型** 到 ComfyUI 機器（清單與路徑見 [模型下載與產線 seed 操作說明](../docs/2026-06-16_模型下載與產線seed操作說明.md)）。
2. 在 ComfyUI **載入官方/社群範本** → 換成自己下載的模型 → 跑通一次。
3. 用 ComfyUI「**Save (API Format)**」匯出 → 存成 `workflows/<image|video|music>/<名稱>.json`（去掉 `.PLACEHOLDER`）。
4. 確認該 JSON 含主流程要求的節點（見下表），其餘節點不限。
5. 跑 `python scripts/seed_routes.py`（預設讀 `seed_manifest.json`）登入路由表。
6. 用 `GET /api/routes`、`GET /api/workflows` 確認登入成功。

## 主流程對 workflow 的「節點契約」
service 不解析整張圖，只用 `class_type` 找特定節點塞值（[`services/video.py`](../orchestrator/services/video.py) `_build_*_overrides`、[`services/music.py`](../orchestrator/services/music.py) `_build_music_overrides`）。匯出的 workflow **至少要含**：

| task_type | 必含節點 class_type | service 會塞什麼 |
|---|---|---|
| **image** | `CLIPTextEncode`（正向提示） + `KSampler` 或 `KSamplerAdvanced` | prompt 文字塞進 CLIPTextEncode、seed 塞進 KSampler |
| **video**（i2v） | `LoadImage` | 把上傳的冠軍圖檔名塞進 LoadImage |
| **music** | `TextEncodeAceStepAudio1.5`（ACE-Step）**或** `CLIPTextEncode`/`TextInput`/`StringInput`/`PromptInput` 任一 | ACE：prompt→`tags`、DNA `tempo_bpm`→`bpm`、`key`→`keyscale`（結構化輸入）；其餘：prompt→`text` |

> 另外每張 workflow 都要有自己的輸出節點（image→SaveImage、music→SaveAudio/SaveAudioMP3），ComfyUI 才會產出檔案供 client 取回。
> `model_length_secs`（單次可生成秒數上限，D-023/FR-009）在 `seed_manifest.json` 設定，不在 workflow JSON 內。

## 命名
- 真檔：`<type>/<模型名>.json`（例 `image/qwen_image.json`）
- 佔位：`<type>/<模型名>.PLACEHOLDER.json`（seed 腳本預設拒絕登入含佔位標記的檔）
