# Dashboard 三大增強 — 媒體預覽 / 節點模型管理 / 硬體監控修整（開發規劃）

> 建立：2026-06-20 ｜ 讀者：接手實作的 AI／開發者（本文件自含，前後端皆規劃）
> 性質：開發規劃（docs 慣例）。現況均於 2026-06-20 查證、附行號。
> 對應：FR-070/071/072（Dashboard）、D-005/D-026/D-027、S-026（Dashboard 完整）增補
> 相關：[端到端首次真跑紀錄](2026-06-19_S000-端到端首次真跑紀錄-Sprint1里程碑.md)、CLAUDE.md

---

## 0. 總覽

| Part | 主題 | 一句話 | 後端改動 | 前端改動 |
|---|---|---|---|---|
| **1** | 媒體預覽 | 讓圖/影/樂能在 Dashboard 看（YouTube 式串流） | 新增 media serve 端點（Range 串流） | 縮圖/影片/音樂播放器、成片+文案 |
| **2** | 節點與模型管理 | 工作站(節點)新增刪除＋讀該節點模型下拉＋測試反應秒數 | 新增 `comfy_node` 表＋comfy client 查詢/健檢＋API | 角色頁加節點區、模型下拉、測試鈕 |
| **3** | 硬體監控修整 | 補上 CPU/RAM/GPU 使用率、移除冗餘說明、納入節點硬體 | 裝 psutil、監控對象擴及 ComfyUI 節點 | 補使用率顯示、刪說明文字 |

**三 Part 的交集**：Part 2 的「節點」與 Part 3 的「硬體監控對象」是同一組生成工作站 → **節點是一等公民**，硬體監控與測試反應秒數都掛在節點上。建議實作順序 **2 → 3 → 1**（節點概念先立起來，硬體與測試才有依附；媒體預覽獨立、可平行）。

**設計決策（已定案 2026-06-20，採用建議）**：
- **D-A ✅**：建獨立 `comfy_node` 表（節點成為一等公民，Part 2/3 共用）。
- **D-B ✅**：硬體監控對象擴及各 ComfyUI 節點（先裝 psutil 修 orchestrator 宿主 CPU/RAM、再透過節點 `/system_stats` 接節點 GPU）。
- **D-C ✅**：media 端點用「API + 權限驗證」（非 StaticFiles 直掛 storage），可控、與 retention 一致。

---

# Part 1 — 媒體預覽（圖片 / 影片 / 音樂）

> 你最強調的部分。先回答你的三個疑問，再給後端＋前端規劃。

## 1.1 你的疑問解答

**Q：可以像 YouTube 那樣（串流）嗎？還是一定要把影片/照片載到本地端？**
A：**可以做到 YouTube 式串流，不需要先下載整檔。** 原理：瀏覽器 `<video>` 會自動對 server 發 **HTTP Range 請求**（「先給我 0~1MB」），server 回 **206 Partial Content** 一段一段給 → 邊載邊播、可拖曳進度條。本專案的 FastAPI 0.115 / Starlette 的 `FileResponse` **原生支援 Range/206**（無需自己刻），所以後端只要把 storage 的檔案用 `FileResponse` 吐出來就有串流效果。

**Q：這種載入是永久性還是臨時性？**
A：分兩端看，**兩者都不需要「永久複製一份給網站」**：
- **Server 端**：媒體檔本來就在 `storage/projects/<job>/`，是**持久檔案**（直到 retention 到期清理，靠 `uploaded_at` 計時）。media 端點只是**即時讀這個原檔**回傳，不複製、不搬移。
- **瀏覽器端**：串流是**臨時的**（資料在分頁記憶體/HTTP 快取，關掉分頁就沒）。下次看再重新串流。
- 結論：**不需要額外的永久載入**。直接 serve storage 原檔即可；retention 清掉後端點自然回 404（前端顯示「已過保留期清理」）。

**Q：所以一定要載入本地端嗎？**
A：不用。「本地端載入」（把整檔下載到瀏覽器）只適合小圖縮圖。影片/音樂用串流（Range）最好——不佔使用者硬碟、開即播。

## 1.2 現況
- `Asset.path` 存**絕對路徑**（如 `/app/storage/projects/.../candidates/x.png`），可直接餵 `FileResponse`（[db.py Asset](../orchestrator/models/db.py) 行 109-135）。
- 後端 **完全沒有** serve storage 媒體（[main.py](../orchestrator/main.py) 只 mount `/dashboard`、`GET /` 回 console.html）。
- `GET /api/jobs/{id}/assets`（[jobs.py:175](../orchestrator/api/jobs.py)）只回 metadata（含 path），不吐檔。
- 前端 `buildImageCands`（[console.html:715](../dashboard/bgm-factory-console.html)）只畫**佔位卡**（candidate 01 + 冠軍標籤），無 `<img>`；**無 `<video>`/`<audio>`**；ready 成片完全不展示。
- retention（[retention.py](../orchestrator/services/retention.py)）：`uploaded_at` 為 None 前**不清任何檔**；`cover.jpg`/`.txt`/`.json` 永久保留。
- **成片 `ready/final.mp4` 不一定有 Asset record**（是 packaging 複製產生）→ media 端點設計要涵蓋「依 asset_id」與「依 job 的 ready 檔」兩種取法。

## 1.3 後端規劃

### 1.3.1 媒體 serve 端點（核心）
新增（建議放 [api/jobs.py](../orchestrator/api/jobs.py) 或新 `api/media.py`）：

```
GET /api/jobs/{job_id}/assets/{asset_id}/media   → 串流該 asset 的媒體檔
GET /api/jobs/{job_id}/ready/{name}              → 串流 ready/ 下的成品（final.mp4 / cover.jpg）
```

實作要點：
1. **回傳用 `FileResponse(path, media_type=...)`** — Starlette 自動處理 Range/206、Content-Length、Content-Type。影片拖曳/串流免費得到。
2. **安全（必做）**：
   - 驗 `asset_id` 屬於該 `job_id`（查 DB），不符回 404。
   - **防路徑遍歷**：解析後的真實路徑必須在 `settings.storage_root` 之下（`os.path.realpath` 後 `startswith`），否則拒絕。ready 端點的 `{name}` 只允許白名單（`final.mp4`/`cover.jpg`/…）或 `secure_filename`。
   - 唯讀；不接受寫入。
3. **media_type 對照**：`.png/.jpg→image/*`、`.mp4→video/mp4`、`.mp3→audio/mpeg`、`.aac→audio/aac`。
4. **檔案不存在（retention 已清）** → 404 + `{error:"media_gone"}`，前端顯示「已過保留期」。
5. **為何不用 `StaticFiles` 直掛 storage**（D-C）：直掛會把整個 storage 無差別暴露、繞過 asset 權限與 job 歸屬驗證，也不好做「已清理」語意。**用 API 端點**可驗證、可控、與 retention 一致。

### 1.3.2 與 retention 的關係
- media 端點**只讀**，不改 `uploaded_at`、不影響清理時鐘。
- 清理後端點回 404 是正常行為（媒體本就該被清）。前端容錯即可。

## 1.4 前端規劃（[console.html](../dashboard/bgm-factory-console.html) progress view）

1. **候選圖縮圖**：`buildImageCands` 的每張 thumb 內加
   `<img loading="lazy" src="/api/jobs/${jobId}/assets/${a.id}/media" alt="candidate ${n}">`
   （冠軍加邊框、淘汰加灰階；點擊放大 lightbox 可選）。
2. **影片播放器**：progress view 加一個「成片/影片」卡，winner 影片或 ready/final.mp4：
   `<video controls preload="metadata" src="/api/jobs/${id}/ready/final.mp4"></video>`
   （`preload="metadata"` 只先抓中繼資料，播放才串流——省頻寬）。
3. **音樂播放器**：音樂 asset（type=music）用 `<audio controls preload="none" src=".../assets/${id}/media">`；可一次列多個候選（anchor 標記）。
4. **成片頁 + 文案**：job `ready` 時，progress view 顯示 final.mp4 播放器 + 封面 + 標題/描述/tags（讀現有 ready/copy.json，可另開端點或併入 assets）。
5. **容錯**：`<img onerror>` / `<video>` 載入失敗 → 顯示「媒體不存在或已清理」。
6. **RWD**：縮圖 grid 與播放器寬度自適應（沿用現有 `.thumbs` 樣式，D-027 輕量）。

## 1.5 API spec（Part 1）
| 端點 | 方法 | 回傳 | 備註 |
|---|---|---|---|
| `/api/jobs/{id}/assets/{asset_id}/media` | GET | FileResponse（206 可串流） | 驗歸屬+防遍歷 |
| `/api/jobs/{id}/ready/{name}` | GET | FileResponse | name 白名單 |
| （沿用）`/api/jobs/{id}/assets` | GET | metadata 清單 | 前端先拿清單再組 media URL |

## 1.6 最後檢查目標（Part 1）
- [ ] 候選圖在 progress 頁顯示真縮圖（非佔位卡），冠軍/淘汰標記正確。
- [ ] 影片可在頁面內播放、**可拖曳進度條**（驗 206/Range 生效，非整檔下載）。
- [ ] 音樂候選可播放。
- [ ] ready 成片 + 文案可在頁面看到。
- [ ] 路徑遍歷被擋（嘗試 `..` / 非本 job asset → 404）。
- [ ] retention 清理後端點回 404、前端不破版。
- [ ] 後端端點有單元測（歸屬驗證、防遍歷、media_type、404）。

---

# Part 2 — 節點與模型管理（角色/模型左側面板）

## 2.1 現況
- **「節點/工作站」目前沒有獨立資料表**：ComfyUI 位址只存在 `routing_rule.endpoint`（純文字欄）與環境變數 `COMFY_ENDPOINTS`（[config.py](../orchestrator/config.py)）。新增路由時 endpoint 是**手打文字**（[providers.py routes](../orchestrator/api/providers.py)、前端 `_routeBlock`）。
- `Provider` 表（LLM 供應商）有 `models` JSONB，但那是**手填**清單，非從機器讀。
- **comfy client 沒有「列某節點可用模型」的方法**（[comfy.py](../orchestrator/clients/comfy.py) 只有 submit/fetch）；但 ComfyUI 原生 `GET /object_info` 可回各 loader（UNETLoader/CheckpointLoaderSimple/VAELoader/CLIPLoader…）的**可用模型清單**。
- **沒有測試/健檢端點**，前端無測試按鈕。
- 前端 view-roles（[console.html renderRoles ~976](../dashboard/bgm-factory-console.html)）已有：角色→供應商→模型三層、供應商管理、workflow 管理、路由規則（endpoint 純文字欄）。

## 2.2 你的需求拆解（對照畫面）
> 「左側面板…有 studio 或各節點的新增/刪除…填完節點電腦資訊後，後面要有模型清單（讀該節點電腦資訊、下拉選用哪個模型）…後面還要有測試按鈕，點完出現反應秒數。」

拆成 4 個能力：
1. **節點 CRUD**：新增/刪除/編輯生成工作站（ComfyUI / studio）。節點 = {名稱, endpoint, 類型, 啟用}。
2. **讀節點模型清單**：填完節點 endpoint → 後端去該節點 `GET /object_info` 拉「已安裝模型」→ 前端**下拉選單**選用。
3. **下拉選用模型** → 綁到路由/workflow（哪個 task 用該節點的哪顆模型）。
4. **測試按鈕 → 反應秒數**：ping 該節點測往返延遲（與「能否生成」健檢），顯示秒數（並存起來，供硬體監控彙整，見 Part 3）。

## 2.3 後端規劃

### 2.3.1 資料模型（D-A ✅ 已定案：建 `comfy_node` 表）
新增 migration + ORM `ComfyNode`：
```
comfy_node
  id (uuid)
  name           # 人類可讀，如 "工作站A / 192.168.1.216"
  endpoint       # http://192.168.1.216:8188（unique）
  kind           # 'comfyui' | 'studio' | ...（你提到的 studio 當一種 kind）
  is_active      # soft 停用（NG-008，不硬刪）
  last_tested_at # 最近測試時間
  last_latency_ms# 最近反應秒數（給硬體監控/排序）
  note
  created_at / updated_at
```
- **與 `routing_rule.endpoint` 的關係（漸進、向後相容）**：routing_rule 仍保留 `endpoint` 字串（不破壞現有 seed），但**前端新增/編輯路由時，endpoint 改從 `comfy_node` 下拉選**（不再手打）。日後可加 `routing_rule.node_id` FK 完全解耦（列為後續）。
- `COMFY_ENDPOINTS` env 可作為**首次啟動 seed `comfy_node` 的來源**。

### 2.3.2 comfy client 擴充（[comfy.py](../orchestrator/clients/comfy.py)）
```python
async def get_object_info(endpoint) -> dict          # GET /object_info
async def list_models(endpoint) -> dict[str, list]   # 解析 object_info，回 {loader: [模型檔...]}
async def ping(endpoint) -> float                     # GET /system_stats 或 /，回往返秒數；逾時拋
```
- `list_models`：從 `object_info` 取各 loader 的 `input.required.<ckpt_name|unet_name|vae_name|clip_name>[0]`（那是可用檔清單）。整理成 `{"UNETLoader":[...], "CheckpointLoaderSimple":[...], "VAELoader":[...], ...}`。
- `ping`：打 ComfyUI 輕量端點（`/system_stats` 200 即可），用 `time.perf_counter()` 量往返；設逾時（如 5s），失敗回 None/拋。

### 2.3.3 新 API（建議新 `api/nodes.py`）
| 端點 | 方法 | 作用 |
|---|---|---|
| `/api/comfy-nodes` | GET | 列所有節點（含 last_latency_ms） |
| `/api/comfy-nodes` | POST | 新增節點（name/endpoint/kind） |
| `/api/comfy-nodes/{id}` | PUT/DELETE | 編輯／soft 停用 |
| `/api/comfy-nodes/{id}/models` | GET | 即時拉該節點 `/object_info` → 回 `{loader:[模型...]}`（供下拉） |
| `/api/comfy-nodes/{id}/test` | POST | ping 該節點 → 回 `{ok, latency_ms}`，並寫回 `last_tested_at/last_latency_ms` |

## 2.4 前端規劃（view-roles 加區塊）
1. **「生成節點(工作站)」管理區**（類似現有供應商區 `_provBlock`）：
   - 清單：每節點顯示 name / endpoint / kind / 啟用 / **最近反應秒數** / 〔測試〕〔刪除〕。
   - 新增表單：name + endpoint + kind 下拉（comfyui/studio）。
2. **模型下拉（讀節點）**：節點存好後，點「載入模型」→ `GET /api/comfy-nodes/{id}/models` → 依 loader 分組的**下拉選單**，選要用的模型。
   - 這個下拉接到「新增/編輯路由規則」：選 task_type + 節點 + 該節點的模型 → 組成路由（取代現在手打 endpoint）。
3. **測試按鈕**：每節點一顆〔測試〕→ `POST /test` → 成功顯示「✅ 0.12s」、失敗「✗ 逾時」；秒數同步更新清單欄位（並餵 Part 3 硬體監控的節點延遲）。
4. 事件委派沿用現有 renderRoles 的 change/click pattern。

## 2.5 最後檢查目標（Part 2）
- [ ] 可新增/編輯/soft 刪除節點；停用走 is_active（不硬刪，NG-008）。
- [ ] 填節點 endpoint → 「載入模型」拉到該節點真實模型清單、下拉可選。
- [ ] 〔測試〕顯示反應秒數；節點離線時顯示失敗、不卡 UI。
- [ ] 新增路由規則時 endpoint 從節點下拉選（不再手打）；既有 seed 路由仍可用（向後相容）。
- [ ] 後端 comfy client `list_models`/`ping` 有單元測（mock object_info / 逾時）。

---

# Part 3 — 硬體監控修整

## 3.1 現況與「看不到使用率」的根因
[hardware.py `_sample_hardware`](../orchestrator/api/hardware.py) 採 CPU/RAM（psutil）、GPU（nvidia-smi）。前端 `_hwRealtime`/`_hwCard`（[console.html ~1036](../dashboard/bgm-factory-console.html)）每 10s 輪詢渲染，邏輯本身完整。**看不到使用率的三個根因**：
1. **`requirements.txt` 沒有 `psutil`** → 容器內 `import psutil` 失敗、被 `except ImportError: pass` 無聲吞掉 → `cpu_pct/ram_pct` 回 **0**。（最直接的元兇）
2. **採集對象是 orchestrator 容器宿主，不是 ComfyUI 工作站**；且容器內 psutil 看的是 cgroup、非宿主真值。
3. **容器無 GPU passthrough** → 容器內 `nvidia-smi` 看不到實體卡 → `gpus=[]`（前端顯示「無 GPU 讀數」）。

## 3.2 監控對象決策（D-B，關鍵）
> 重型 GPU 在 **ComfyUI 工作站**（192.168.1.216），那才是你真正想盯的。orchestrator 容器只是大腦。

**已定案（D-B）：硬體監控 = orchestrator 宿主 + 各 ComfyUI 節點**（與 Part 2 的節點整合）：
- **orchestrator 宿主**：裝 `psutil`（修根因 1）→ CPU/RAM 有值。
- **各 ComfyUI 節點 GPU**：透過節點 HTTP API 取——ComfyUI `GET /system_stats` 回 `devices`（含 VRAM total/free）；GPU util%/temp 若 system_stats 不足，於節點端用 nvidia-smi 或評估擴充。**取節點硬體不需在容器跑 nvidia-smi**（改成打節點 API，繞過 passthrough 問題）。
- 採集仍**低頻+快取**（D-026/D-027），多節點則逐節點輪詢、錯開。

> 若先求快：**只做根因 1（裝 psutil）** 讓 orchestrator CPU/RAM 立刻有值；節點 GPU 監控列為 Part 3 的第二步（依賴 Part 2 節點表）。

## 3.3 後端規劃
1. **`requirements.txt` 加 `psutil`**（修 CPU/RAM=0）；重建容器生效。
2. **採集擴充為多來源**：realtime/aggregate 的回應結構加「來源/節點」維度（orchestrator vs 各 node）。`hardware_sample` 表（migration 0005 已有）可加 `source`/`node_id` 欄區分（需新 migration）。
3. **節點 GPU 取得**：新增「對每個 active `comfy_node` 打 `/system_stats`」的採樣（與 Part 2 共用 comfy client）；util/temp 視 ComfyUI 回傳能力，不足則標「N/A」誠實顯示，不假裝有值。
4. **測試反應秒數**：Part 2 的 `last_latency_ms` 在硬體監控頁以「各節點延遲」呈現（呼應你「測試秒數出現在硬體監控」）。

## 3.4 前端規劃
1. **修使用率顯示**：psutil 裝好後 CPU/RAM 卡自然有值；GPU 卡改顯示「各 ComfyUI 節點」的 GPU/VRAM（取自節點 /system_stats），無 util 時顯示 VRAM + 「util N/A」。
2. **移除冗餘說明文字**：刪 [console.html:1089](../dashboard/bgm-factory-console.html)
   `「GPU / CPU / VRAM / 溫度即時讀數與趨勢。後端低頻取樣彙整、前端低頻取結果，不增工作站負擔（D-026/D-027）。」`
   - 順帶檢視其他 view 上方說明（時段 832、停損 883、角色 991 等）→ **本任務只移除你指定的硬體頁這句**；其餘若要一併精簡，請列入同一決策（避免逐頁順手改，D-040）。
3. **節點延遲區**：硬體頁加「各節點反應秒數」小卡（資料來自 Part 2 test）。

## 3.5 最後檢查目標（Part 3）
- [ ] `psutil` 入 requirements、重建後 CPU/RAM 顯示真實數值（非 0）。
- [ ] GPU/VRAM 顯示**ComfyUI 節點**的讀數（或誠實標 N/A），不再只看空的容器。
- [ ] 硬體頁第 1089 行說明文字移除、RWD 不破。
- [ ] 各節點反應秒數可見。
- [ ] 採集維持低頻+快取（D-026/D-027），多節點不造成負擔。

---

## 4. 跨 Part 的待決策與施作順序

**設計決策（已定案 2026-06-20，採用建議）**：
- **D-A ✅** 建 `comfy_node` 表（節點成為一等公民，Part 2/3 共用）。
- **D-B ✅** 硬體監控對象擴及 ComfyUI 節點（分兩步——先裝 psutil，再加節點 GPU）。
- **D-C ✅** media 用 API 端點（非 StaticFiles），可控+retention 友善。
- 測試反應秒數：節點面板就近顯示 + 同步硬體監控節點延遲區（兩處都顯示）。

**建議施作順序**：
1. **Part 2 節點表 + comfy client（list_models/ping）+ 節點 CRUD/test API** — 立起「節點」概念。
2. **Part 3** — 先裝 psutil（最小修，立即見效）；再接節點 GPU（依賴 Part 2）；移除說明文字。
3. **Part 1 媒體預覽** — 獨立，可與上面平行；後端 media 端點 + 前端播放器。

**範圍紀律（D-040）**：三 Part 各自獨立 commit、各附驗收/測試；途中發現的其他問題另記，不順手併改。新增資料表/欄位走 migration；節點/路由 soft 停用不硬刪（NG-008）。

## 5. 對應規格（待回填）
- 本規劃落地後，於產品規格書補 FR（媒體預覽、節點管理、節點硬體監控），設計手冊補 D-A/D-B/D-C 決策，開發手冊補對應 S-xxx。commit 引用之。
