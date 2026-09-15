# 本地背景音樂影片自動產線（BGM Factory）— 開發執行手冊

> 對應規格書版本：v1.1
> 對應設計決策手冊版本：v1.1
> 最後更新：2026-06-03（v1.1 增補）

---

## 1. 技術選型

### 1.1 技術棧

| 層級 | 選擇 | 版本 | 理由 |
|------|------|------|------|
| 編排器 / 後端 | Python + FastAPI | Py 3.11+ | 有狀態迴圈邏輯（選圖/育成/停損）用程式最順（D-007）；FastAPI 同時提供控制 API |
| 任務佇列/排程 | APScheduler（行程內）+ 自建狀態機 | latest | 單機任務量足夠；定時 + 佇列 |
| 串接/通知膠水 | n8n | latest | 簡單串接與 Telegram 通知拖拉即可（D-007） |
| 資料庫 | PostgreSQL | 16（沿用既有 Dockge 堆疊） | 已有、利於多機讀寫（D-018，待 Q-002） |
| 生成（圖/影片/音樂） | ComfyUI ×N（**工作站未安裝，需先裝 → S-000**） | latest | 跑模型伺服器；workflow JSON 驅動（D-005） |
| 大腦 LLM | LM Studio（內網 OpenAI 相容）+ 可選線上 | latest | 可插拔（D-004） |
| 影片/音訊處理 | ffmpeg | latest | 循環組裝、淡入淡出、音影合成、響度標準化 |
| 音檔 QC | librosa / essentia | latest | 調性/BPM/LUFS/爆音/靜音偵測 |
| 圖片疊字（封面/字卡） | Pillow | latest | 文字疊圖 |
| Dashboard 前端 | vanilla HTML/JS（`bgm-factory-console.html`，淺色儀表盤、RWD）由 FastAPI 提供靜態頁 | - | 單人工具、原型已成形（D-009/D-033） |
| 部署 | Docker Compose / Dockge + systemd；**對外端口 3500（本專案範圍 3500–3599）** | - | 沿用既有基礎設施；**獨立 DB/資源**（C-006） |

> 已有基礎設施（沿用）：Dockge 管理的 `aiai_chat` 堆疊含 Postgres+pgvector、Redis、MinIO 等；本專案的 Postgres 可共用或獨立一庫。

### 1.2 專案結構

```
bgm-factory/
├── orchestrator/                 # 編排器（FastAPI）
│   ├── main.py                   # FastAPI 入口、控制 API
│   ├── statemachine.py           # 七階段狀態機（核心迴圈）
│   ├── scheduler.py              # APScheduler 排程 + 時段窗判定
│   ├── api/                      # 控制/狀態 API 路由（jobs, config, providers...）
│   ├── services/                 # 商業邏輯
│   │   ├── selection.py          # 選材/趨勢分析/DNA 產生
│   │   ├── video.py              # 圖片/圖生影片/組裝
│   │   ├── music.py              # 音樂 DNA/錨點/育成/編排/QC
│   │   ├── copy.py               # 文案
│   │   └── packaging.py          # 組裝打包到待上傳夾
│   ├── clients/                  # 外部整合
│   │   ├── comfy.py              # ComfyUI client（/prompt, /history, /view, ws）
│   │   └── llm.py                # LLM client（角色→供應商→模型路由）
│   ├── gates.py                  # Gate 引擎
│   ├── stoploss.py               # 迭代停損控制
│   ├── routing.py                # 生成路由表 / 角色登錄表
│   ├── models/                   # SQLAlchemy 資料模型
│   └── qc/                       # librosa/essentia 偵測
├── workflows/                    # ComfyUI workflow JSON（API 格式）
│   ├── image/  video/  music/    # 各任務類型的 workflow，依路由表引用
├── prompts/                      # 各 LLM 角色的 system prompt 範本
├── dashboard/                    # 前端靜態頁（bgm-factory-console.html，淺色儀表盤/RWD）
├── storage/                      # 預設主儲存庫（可再掛 NAS/其他庫，D-035）
│   ├── .bgmfactory-library.json  #   庫標記檔（library_id/label/版本）
│   └── projects/
│       └── 2026-06-06__morning-jazz__J-1042/   # 建立日期__類型__J-id
│           └── {candidates,selected,cover,ready,rejected}/  # 要用 vs 沒選用 分開
├── migrations/                   # DB migration
├── docker-compose.yml
└── CLAUDE.md
```

### 1.3 已存在可復用的資源

| 資源 | 位置 | 用途 | 備註 |
|------|------|------|------|
| Render Console 前端 | bgm-factory-console.html | Dashboard 前端 | 淺色儀表盤、RWD；佇列+進度 hi-fi、其餘六頁為可導覽骨架，接後端 API 即可 |
| Postgres（Dockge 堆疊） | 既有 `aiai_chat` | 任務資料庫 | 共用或開獨立庫 |
| ComfyUI 既有 workflow | 本地/社群 | 圖/影片/音樂生成 | 換成自己的模型後存 API 格式 JSON（A-001） |
| LM Studio 內網服務 | 192.168.x.x:1234 | LLM 角色 | OpenAI 相容（A-002） |

---

## 2. 開發順序與依賴

### 2.1 依賴圖

```
[S-001 專案/Compose] ──→ [S-002 資料庫 schema] ──→ [S-005 登錄/路由表]
                                              ──→ [S-006 時段/排程底層]
                                              ──→ [S-007 控制 API 骨架]
[S-003 ComfyUI client] ──┐
[S-004 LLM client/角色層]─┤
                          ▼
[S-010 編排器狀態機] ←─ S-005, S-006, S-007
        │
        ├─→ [S-011 排程器]
        ├─→ [S-012 選材/DNA]   ← S-004
        ├─→ [S-013 圖片+選圖]  ← S-003, S-004
        ├─→ [S-014 圖生影片+組裝] ← S-013
        ├─→ [S-015 音樂DNA+錨點] ← S-003
        ├─→ [S-016 素材家族+編排] ← S-015
        ├─→ [S-017 文案+打包]  ← S-004
        └─→ [S-018 Dashboard 最小版] ← S-007
（Sprint 2 在對應核心 story 之上加深：S-020←S-013, S-021/022←S-015, S-024 Gate←S-010, S-026←S-018 …）
```

### 2.2 Sprint 規劃總覽

| Sprint | 目標 | Stories | 預估工時 |
|--------|------|---------|----------|
| Sprint 0 | 基礎建設（M0 + 整合底層 + ComfyUI 安裝 + 資源治理） | S-000, S-001 ~ S-008 | ~72 hrs |
| Sprint 1 | 核心單支迴圈 end-to-end（即使粗糙） | S-010 ~ S-018 | ~96 hrs |
| Sprint 2 | 各部件完整化（M1–M7 深度） | S-020 ~ S-028 | ~120 hrs |
| Sprint 3 | 收尾打磨 + Phase 2 預留 | S-030 ~ S-034 | ~44 hrs |

### 2.3 里程碑檢查點

| 時間點 | 檢查項目 | 判斷標準 |
|--------|----------|----------|
| Sprint 0 完成 | DB、整合 client、API 骨架可運作 | 可用 curl 對任務庫 CRUD；可用 client 觸發一次 ComfyUI 生成與一次 LLM 回覆 |
| Sprint 1 完成 | 主流程跑得通 | 一鍵觸發後，能自動產出一支「可看的」短測試影片（含音樂/封面/文案）進待上傳夾 |
| Sprint 2 完成 | 功能完整 | 選圖/育成/QC/編排/Gate/停損/Dashboard 全可用，一支 1hr 影片品質達標 |
| Sprint 3 完成 | 可長期運行 | 錯誤自動重試、硬體告警、夜間無人連跑多支不出錯 |

### 2.4 並行開發軌道（多 session 平行）

基礎（Sprint 0）完成後，因模組間只透過任務資料庫溝通（D-008），下列軌道**互不阻塞、可分不同 session 平行開發**；各軌道只依賴 Sprint 0 成果（DB schema、整合 client、登錄/路由表、API 骨架、資源治理）。

| 軌道 | 內容 | 主要 Story | 與其他軌道的唯一接點 |
|------|------|-----------|---------------------|
| A 影片線 | 圖片→選圖→圖生影片→組裝→字卡 | S-013, S-014, S-020, S-027 | 讀 dna_script、寫 asset(image/video) |
| B 音樂線 | 音樂 DNA→錨點→育成→QC→素材家族→編排 | S-015, S-016, S-021, S-022, S-023 | 讀 dna_script、寫 asset(music)/qc_result |
| C 選材線 | 趨勢爬取→分析→DNA 腳本 | S-012, S-033 | 寫 dna_script |
| D 文案/打包 | 文案→封面→待上傳打包 | S-017 | 讀 asset、寫 ready 檔案 |
| E Dashboard | 監控/調度/設定/K線/RWD | S-018, S-026 | 只讀寫控制 API（API-0xx） |
| F 編排/治理 | 狀態機、排程、Gate、停損、資源治理、看門狗 | S-010, S-011, S-024, S-025, S-008 | 串起 A–D（各軌道可先用 stub 測） |

**平行原則：** 介面契約（DB 欄位、API shape）在 Sprint 0 凍結後，各 session 以任務資料庫的欄位/狀態為契約、先用假資料(stub)各自開發與測試；F 軌道最後把各階段接成完整狀態機。如此各 session 不需互相等待。建議順序：Sprint 0 單線完成 → 開 A/B/C/E 四個 session 平行 → F 整合 → D 收尾。

---

## 3. User Stories（開發任務）

### Sprint 0：基礎建設

---

#### S-001：專案初始化與 Docker Compose
**對應需求：** 基礎建設 **對應設計：** §1.2 **依賴：** 無 **被依賴：** 全部

**描述：** As a developer, I need 專案骨架與容器編排 so that 後續模組有可運行的環境。

**要做的事：**
1. 建立 `bgm-factory/` 目錄結構（§1.2）。
2. 寫 `docker-compose.yml`：FastAPI（orchestrator）、Postgres（共用或獨立庫）、n8n、（ComfyUI/LM Studio 視為外部既有服務，以環境變數指定 endpoint）。
3. 設定 `.env`（見 §5.2）。
4. FastAPI 起一個 `/health` endpoint 驗證可啟動。

**驗收標準：**
- [ ] `docker compose up` 可啟動 orchestrator 與 Postgres
- [ ] `GET /health` 回 200
- [ ] orchestrator 能讀到 `.env` 內 ComfyUI/LM Studio endpoint

**注意事項：** ComfyUI/LM Studio 不放進 compose（它們是既有外部服務）；用 endpoint 連線。
**預估工時：** 6 hrs

---

#### S-002：任務資料庫 schema
**對應需求：** FR-001 **對應設計：** §6（資料模型） **依賴：** S-001 **被依賴：** S-005, S-006, S-007, S-010

**描述：** As a developer, I need 任務與產物的資料表 so that 所有模組共用單一真相來源。

**要做的事：**
1. 依設計決策手冊 §6.1 建立 migration：`video_job`（含 `library_id`、`uploaded_at`）、`dna_script`、`asset`、`qc_result`。
2. 建立設定表：`provider`、`model_role`、`routing_rule`、`comfy_workflow`、`time_window`、`stoploss_config`、`schedule_config`、`storage_library`、`retention_config`。
3. 加索引（status、stage、priority、job_id、library_id、uploaded_at 等）。
4. 寫 seed：插入預設時段窗、預設 Gate 狀態、預設停損值、預設供應商（LM Studio）與角色對應、**預設主儲存庫（storage 目錄，priority=0）**、**預設保留策略（rejected=2 天/selected=30 天/final=30 天，皆 enabled）**。
5. 任務 id 產生器：'J-' + 遞增序號（D-016）。

**驗收標準：**
- [ ] migration 無錯執行；rollback 可用
- [ ] 所有表與欄位符合 §6.1
- [ ] seed 建立預設設定（時段窗 3 段、Gate 4 關、停損 3 迴圈、LM Studio 供應商 + 5 角色）
- [ ] 新 video_job 取得 'J-####' 格式 id

**注意事項：** 刪除一律 soft（status→archived），不寫硬刪 SQL（D-017/NG-008）。
**預估工時：** 8 hrs

---

#### S-003：ComfyUI 客戶端
**對應需求：** FR-030/032/050 整合 **對應設計：** §5.3 **依賴：** S-001 **被依賴：** S-013, S-014, S-015

**描述：** As a developer, I need 一個能驅動任一 ComfyUI instance 的 client so that 圖/影片/音樂生成可程式化。

**要做的事：**
1. 實作 `submit(endpoint, workflow_json, prompt_overrides)`：把 prompt 填入 workflow 指定節點 → `POST {endpoint}/prompt`。
2. 實作進度監看：WebSocket `{endpoint}/ws` 或輪詢 `GET {endpoint}/history/{id}`。
3. 實作 `fetch_output(endpoint, filename)` → `GET {endpoint}/view`，存入指定專案夾子目錄。
4. 失敗重試包裝（次數可設）。

**驗收標準：**
- [ ] 給定一個 image workflow + prompt，能跑完並把輸出檔存到 `storage/.../raw/`
- [ ] 進度可被讀取（完成/失敗）
- [ ] endpoint 不可達時拋出可被上層捕捉的錯誤

**注意事項：** 換模型＝換 workflow JSON，client 不該寫死任何模型名；workflow 與 endpoint 由路由表給（S-005）。
**預估工時：** 10 hrs

---

#### S-004：LLM 客戶端與角色層
**對應需求：** FR-002 整合 **對應設計：** §5.3, §6.3 **依賴：** S-001 **被依賴：** S-012, S-013, S-017

**描述：** As a developer, I need 一個依「角色」呼叫 LLM 的 client so that 各環節用對的模型與 system prompt。

**要做的事：**
1. 實作 `chat(role, messages)`：依角色查登錄表得供應商+模型，載入 `prompts/{role}.md` 當 system prompt，`POST {endpoint}/v1/chat/completions`。
2. 支援本地（LM Studio）與線上（OpenAI 相容）供應商；線上需帶金鑰。
3. 線上失敗可退回本地模型（可設）。
4. 視覺角色（評審）支援帶入圖片（base64/path）。

**驗收標準：**
- [ ] `chat('趨勢分析師', ...)` 能用 LM Studio 回覆
- [ ] 切換某角色到另一供應商/模型後，呼叫自動改走新模型（不改程式）
- [ ] 評審角色能接收圖片並回評分

**注意事項：** 音樂生成不走此 client（音樂是 ComfyUI 本地，純本地，C-001）。
**預估工時：** 10 hrs

---

#### S-005：三層登錄表與生成路由表
**對應需求：** FR-002, FR-003 **對應設計：** §6.3, §8 D-005/D-006 **依賴：** S-002 **被依賴：** S-003, S-004, S-010

**描述：** As a developer, I need 登錄/路由表的資料與讀寫 so that 換模型/分機/換角色只改設定。

**要做的事：**
1. 角色登錄表 CRUD（角色→供應商→模型）。
2. 供應商/金鑰 CRUD（含模型清單）。
3. 生成路由表 CRUD（任務類型/曲風 → workflow + endpoint）。
4. 提供查詢函式給 client 用（`resolve_role(role)`、`resolve_route(task_type, genre)`）。

**驗收標準：**
- [ ] 可透過 API 新增供應商、輸入金鑰、選模型
- [ ] 可把某曲風路由到指定 workflow + 指定機器 endpoint
- [ ] client 透過 resolve 函式取得正確目標

**預估工時：** 6 hrs

---

#### S-006：時段資源政策與分級排程底層
**對應需求：** FR-005, FR-006 **對應設計：** §8 D-012/D-015 **依賴：** S-002 **被依賴：** S-010, S-011

**描述：** As a developer, I need 時段窗判定與任務分級 gating so that 重型工作排離峰、白天讓位。

**要做的事：**
1. 實作 `active_window(now)`：依 `time_window` 設定（含跨午夜）回傳目前時段。
2. 任務分級標籤：CPU 輕量 / GPU 互動 / GPU 重型。
3. 實作 `can_run(task_class, now)`：依目前時段允許級別判定可否執行。
4. 機器保留設定：某 endpoint 可標「整天供產線 / 白天保留給人」。

**驗收標準：**
- [ ] 改時段窗後，`active_window` 立即反映
- [ ] 尖峰時段 GPU 重型任務 `can_run` 回 false（依預設）
- [ ] CPU 輕量任務任何時段皆可跑
- [ ] **逆境**：時段以**操作者設定時區的本地時間**判定（非 UTC）——設台灣 02:00 即在本地 02:00 落離峰、放行 gpu_heavy（D-037）

**注意事項：** 互動級（操作者在 Dashboard 按的重生）即使尖峰也允許（用預留算力）。時段時間基準為 `TIMEZONE`（預設 Asia/Taipei），非 UTC。
**預估工時：** 6 hrs

---

#### S-007：狀態/控制 API 骨架
**對應需求：** FR-072 **對應設計：** §5.1 **依賴：** S-002 **被依賴：** S-018

**描述：** As a developer, I need 控制/狀態 API so that Dashboard 能讀寫任務與設定。

**要做的事：**
1. 實作 API-001~005（jobs 列表/單筆/觸發/更新/產物）。
2. 實作 API-010~013（windows/gates/stoploss/schedule 讀寫）。
3. 實作 API-020~022（providers/roles/routes）。
4. 實作 API-030/031（hardware/logs，hardware 可先回 mock）。
5. 提供 dashboard 靜態頁掛載。

**驗收標準：**
- [ ] curl 可完成 jobs 的 GET/POST/PATCH
- [ ] config 各 endpoint 可讀寫並持久化到 DB
- [ ] Dashboard 靜態頁可被存取

**預估工時：** 6 hrs

---

### Sprint 1：核心單支迴圈（end-to-end）

---

#### S-010：編排器主迴圈/狀態機
**對應需求：** FR-010 **對應設計：** §8 D-007/D-008，產品規格書 §4.1 **依賴：** S-005, S-006, S-007 **被依賴：** S-011~S-018, S-024

**描述：** As a developer, I need 七階段狀態機 so that 單支影片能自動依序推進。

**要做的事：**
1. 定義階段：選材→DNA→生圖選圖→圖生影片→音樂製作→文案→待上傳。
2. 每階段一個 handler，呼叫對應 service，完成後更新 `video_job.stage/status` 與產物。
3. 每次推進前以 `can_run` 檢查時段；不允許則任務置「queue」等待時段切換。
4. 階段失敗 → 標 error + 原因，停止推進。
5. （Gate 鉤子預留：每階段後若該關開啟則置「等待審批」——完整邏輯在 S-024）。

**驗收標準：**
- [ ] 一筆任務能從 stage 0 自動跑到 stage 6（用 stub service 也可先驗）
- [ ] 重型階段在尖峰時段會等待、時段切換後續跑
- [ ] 任一階段失敗會標 error 並停下，不續跑
- [ ] 每次推進都正確更新任務庫
- [ ] **逆境**：打開某 manual gate 後，任務確實停在待審批（`awaiting`）且**連續多輪輪詢都不前進**（不被主迴圈當 `queue` 撈回續跑）；approve 後續跑、reject 退回該階段重做；upload gate 會擋住、不自動 `ready`（D-038，見 docs 修補方案 F2）

**注意事項：** 影片線（S-014）與音樂線（S-016）可並行，但需共用 GPU 排程 gating；先序列跑通再做並行。Gate hold 一律用 `awaiting`，**不可用 `queue`**（會被主迴圈撈回）。
**預估工時：** 14 hrs

---

#### S-011：排程器
**對應需求：** FR-011 **對應設計：** §1（scheduler） **依賴：** S-006, S-010 **被依賴：** -

**描述：** As an operator, I want 定時自動起跑 so that 夜間無人也能產片。

**要做的事：**
1. APScheduler 每日於 `schedule_config.time` 觸發 `create_job()` 並進入狀態機。
2. 手動觸發 API（API-003）。
3. 防疊跑：若上一輪未完成且佇列深度達上限，略過或排隊（依設定）。

**驗收標準：**
- [ ] 設定 02:00，模擬到點會建立新任務並開始（以 `TIMEZONE` 本地時間，D-037）
- [ ] 停用排程後不自動起跑，但手動觸發仍可
- [ ] 上一輪未完成時不重複疊跑
- [ ] **逆境**：從 API 改排程時間/停用排程，**不需重啟即生效**（update_schedule 後呼叫 reload）

**預估工時：** 6 hrs

---

#### S-012：選材→趨勢分析→DNA 腳本
**對應需求：** FR-020, FR-021, FR-022 **對應設計：** §6.2, §6.3 **依賴：** S-004 **被依賴：** S-013, S-015, S-017

**描述：** As the system, I need 產出每支影片的 DNA 腳本 so that 後續所有產物有共同源頭。

**要做的事：**
1. 趨勢爬取（v1 先用簡化來源：可設定的關鍵字 + 取一批同類影片 metadata；反爬風險見 R-002）。
2. 「趨勢分析師」角色把資料 → 熱門曲風/語系/建議發布時段（寫入 dna_script.source_analysis）。
3. 「製作人」角色依分析產出 DNA 腳本所有欄位（§6.2），含氛圍→速度/強弱對應、獨特性平衡原則。
4. 寫入 `dna_script` 並關聯任務。

**驗收標準：**
- [ ] 觸發後產出一份含全部必要欄位的 DNA 腳本
- [ ] 腳本含 visual_style（供圖片）與 atmosphere_to_dynamics（供音樂）
- [ ] 建議發布時段被記錄（供 Dashboard 顯示）

**注意事項：** v1 容許爬取簡化；介面要預留之後換官方 API/半人工清單（S-033）。
**預估工時：** 12 hrs

---

#### S-013：圖片生成 + 基本選圖
**對應需求：** FR-030, FR-031（基本） **對應設計：** §2.2, §6 **依賴：** S-003, S-004 **被依賴：** S-014, S-020

**描述：** As the system, I need 依 DNA 生圖並選出冠軍 so that 影片有定調的視覺。

**要做的事：**
1. 依路由表挑 image workflow + endpoint；用 DNA.visual_style 組 prompt；生 5 張。
2. 程式初篩（解析度/明顯瑕疵）。
3. 「評審」角色依 DNA 對候選評分，選冠軍，寫 asset.is_winner。
4. （v1 先不做改 prompt 重生迴圈與新舊比較——留 S-020）。

**驗收標準：**
- [ ] 產出 5 張候選並存入 `raw/`
- [ ] 評審選出 1 張冠軍並標記
- [ ] Dashboard 進度頁可看到 5 張與冠軍

**預估工時：** 12 hrs

---

#### S-014：圖生影片 + 循環組裝
**對應需求：** FR-032, FR-033 **對應設計：** §8 D-010 **依賴：** S-013 **被依賴：** S-026

**描述：** As the system, I need 把冠軍圖變成可循環影片並補滿片長 so that 有完整影片底。

**要做的事：**
1. 冠軍圖 → image-to-video workflow，生 ≥10–15 秒片段。
2. 首尾幀相似度檢查（過門檻才用）。
3. ffmpeg 把片段重複補滿目標片長；**片段間硬切**；**整片最開頭/最結尾加淡入淡出**。
4. 加片頭/片尾字卡（內容取自 DNA.captions，可手動覆寫——編輯介面在 S-027）。

**驗收標準：**
- [ ] 產出一支補滿目標片長的影片
- [ ] 片段接合處無明顯跳動（相似幀門檻把關）
- [ ] 只有整片頭尾有淡入淡出，片段間為硬切
- [ ] 片頭片尾有字卡

**注意事項：** 不在片段間做交叉淡化（NG-009）。
**預估工時：** 12 hrs

---

#### S-015：音樂 DNA 文檔 + 錨點（基本）
**對應需求：** FR-050, FR-051（基本）, FR-052（基本） **對應設計：** §8 D-001/D-002 **依賴：** S-003 **被依賴：** S-016, S-021, S-022

**描述：** As the system, I need 從 DNA 細化音樂規格並選出錨點 so that 整段音樂有穩定地基。

**要做的事：**
1. 「製作人」角色把影片 DNA → 音樂 DNA 文檔（樂器/速度/調性/Melody/Timbre/Dynamics/Texture/Form）。
2. 依音樂 DNA 用 music workflow 生多個候選。
3. 基本自動 QC（librosa：key/bpm/clipping）初篩，選一個合格且可循環者為錨點（v1 先簡化育成——完整在 S-021）。

**驗收標準：**
- [ ] 產出音樂 DNA 文檔（含氛圍→速度/強弱）
- [ ] 生出多個候選並做基本 QC
- [ ] 選出一個錨點並標記

**預估工時：** 14 hrs

---

#### S-016：素材家族 + 音樂編排（基本）
**對應需求：** FR-053, FR-054（基本） **對應設計：** §8 D-001/D-011 **依賴：** S-015 **被依賴：** S-023

**描述：** As the system, I need 由錨點長出段落並補滿片長 so that 有完整背景音樂。

**要做的事：**
1. 由錨點 + 同源 DNA 生少數功能段落（至少：進場、主體、收尾）。
2. ffmpeg 把段落排成目標片長；**段落/歌間直切**（前後速度需順）；2hr＝兩首各 1hr 同調同速。
3. 與影片合成成片（音影合一），輸出到 `music/` 與成片。

**驗收標準：**
- [ ] 產出補滿目標片長的音樂
- [ ] 段落間直切、無淡化，前後速度一致
- [ ] 音影合成成片可播

**注意事項：** v1 段落數可少；完整素材家族與記憶點/故事感在 S-023。
**預估工時：** 12 hrs

---

#### S-017：文案產生 + 上傳打包
**對應需求：** FR-060, FR-061 **對應設計：** §6 **依賴：** S-004 **被依賴：** -

**描述：** As the system, I need 產文案並打包 so that 操作者能直接手動上傳。

**要做的事：**
1. 「文案」角色依操作者提供架構 → 標題/內文/標籤。
2. 封面：取冠軍圖疊字（Pillow，曲風/吸睛文字）。
3. 把成片、封面整進 `ready/`；標題/內文/標籤存成文字檔。
4. 任務狀態→ready，觸發「上傳前」通知。

**驗收標準：**
- [ ] 產出標題/內文/標籤文字檔
- [ ] 產出封面圖（含疊字）
- [ ] `ready/` 內含成片+封面+文案，狀態=待上傳

**預估工時：** 8 hrs

---

#### S-018：Dashboard 最小版
**對應需求：** FR-070, FR-071（基本） **對應設計：** §2.1, §2.2 **依賴：** S-007 **被依賴：** S-026

**描述：** As an operator, I want 看佇列與單支進度 so that 我能掌握產線。

**要做的事：**
1. 接 Render Console 原型的「調度佇列」「製作進度」到真實 API（API-001/002/005）。
2. 佇列：上下移優先序、暫停/恢復、開資料夾（PATCH/連結）。
3. 進度：階段追蹤 + 候選/冠軍（讀 assets）。
4. 頂端列：下一輪排程、目前時段、觸發一輪。

**驗收標準：**
- [ ] 佇列顯示真實任務並可調優先序/暫停
- [ ] 進度頁顯示真實階段與候選/冠軍
- [ ] 觸發一輪會建立任務並出現在佇列

**預估工時：** 6 hrs

---

### Sprint 2：各部件完整化（精簡格式）

---

#### S-020：冠軍挑戰選圖（完整）
**對應：** FR-031 **依賴：** S-013
**要做的事：** 整批不合格 →「提示詞工程師」改 prompt 重生；新批冠軍 vs 舊冠軍比較，無進步留舊；接 S-025 停損。
**驗收：** 全不合格會自動改 prompt 重生｜新舊比較邏輯正確｜達停損上限會停並標需人工介入。 **工時：** 12 hrs

#### S-021：育成測試（完整）
**對應：** FR-051 **依賴：** S-015
**要做的事：** 對入圍 2–3 段各生少量變奏+延伸，比較長出的家族一致性，選最佳地基（非最好聽）。
**驗收：** 會對入圍段做育成｜以一致性而非單段好聽選錨點｜受停損約束。 **工時：** 14 hrs
**Sprint 1 收尾決策回填（D6 / 來源：[收尾接手清單](../docs/2026-06-07_sprint1-收尾-接手執行清單.md) B-3）：** S-015 基本版「選一個**可循環**者為錨點」未實作——目前 QC 只看 key/bpm/clipping/silence，無 loopability 把關（[`music.py`](../orchestrator/services/music.py) / [`qc/audio.py`](../orchestrator/qc/audio.py)）。**本完整版補做**：育成時加簡易 loop 檢查（首尾能量/過零相近），錨點以「家族一致性」而非「單段最好聽」選出，並受停損約束。驗收追加：錨點有可循環性把關。

#### S-022：音檔 QC（完整）
**對應：** FR-052 **依賴：** S-015
**要做的事：** essentia/librosa 偵測 key/bpm/lufs/clipping/silence；計算與錨點偏離；超門檻刷掉重生。
**驗收：** 五項指標皆偵測｜偏離門檻可設｜不合格自動重生（受停損）。 **工時：** 12 hrs

#### S-023：音樂編排（進階）
**對應：** FR-054, FR-055 **依賴：** S-016, S-021
**要做的事：** 完整素材家族（進場/主體/變奏/對比/breakdown/收尾）排出前中後+記憶點+故事感+變奏穿插；響度標準化；定期回錨點避免劣化。
**驗收：** 一小時不是單段 loop｜有記憶點與變奏穿插｜整段響度一致無明顯劣化。 **工時：** 16 hrs
**Sprint 1 收尾決策回填（D7 / 來源：[收尾接手清單](../docs/2026-06-07_sprint1-收尾-接手執行清單.md) B-3）：** S-016 基本版「前後速度一致」未強制也未驗（功能段僅靠 prompt，未用 `deviation_from_anchor` 把關，[`music.py`](../orchestrator/services/music.py)）。**本進階版補做**：對 intro/outro 跑 QC 比對錨點 BPM，超門檻即重生或記 warning。驗收追加：段落間速度差在門檻內，否則有處置。

#### S-024：Gate 引擎
**對應：** FR-012 **依賴：** S-010
**要做的事：** 四關（DNA/冠軍圖/音樂完成/上傳前）開關；命中開啟的關時暫停、寫待審批、通知；通過續跑、退回觸發該階段重做（受停損）。
**驗收：** 各關可獨立開關｜開啟的關會暫停等審批｜通過/退回行為正確｜上傳前固定鎖定。 **工時：** 12 hrs
**Sprint 1 收尾決策回填（D2 / 來源：[收尾接手清單](../docs/2026-06-07_sprint1-收尾-接手執行清單.md) B-3）：** [`video.py`](../orchestrator/services/video.py) `_check_frame_similarity` 在 PIL/抽幀失敗時 `return 1.0`（**fail-open**），相似幀門檻可被靜默繞過。**本關（冠軍圖/自動判定）決策**：dev 環境保留 graceful，**production 抽幀失敗一律記 warning**；當該關 gate=自動判定時改 **fail-closed**（相似幀拿不到→不放行，避免可見接縫流出）。驗收追加：抽幀失敗有 warning log；自動判定關不會誤放可見接縫。

#### S-025：迭代停損設定
**對應：** FR-013 **依賴：** S-010
**要做的事：** 三迴圈（選圖/育成/QC）各設最多次數+最多時間；達上限即停並標需人工介入；Dashboard 可調。
**驗收：** 次數或時間任一到即停｜上限可在 Dashboard 改｜停損觸發有通知。 **工時：** 8 hrs

#### S-026：Dashboard（完整）
**對應：** FR-070, FR-071 **依賴：** S-018
**要做的事：** 接齊硬體監控（API-030）、時段資源、關卡審批、角色/模型、迭代停損、排程六區塊到真實 API。
**驗收：** 六區塊皆能讀寫並持久化｜硬體即時+週/月趨勢｜審批/設定即時生效。 **工時：** 16 hrs

#### S-027：字卡手動編輯
**對應：** FR-034 **依賴：** S-014
**要做的事：** 在進度頁提供字卡內容編輯，覆寫 DNA.captions 並可重組影片頭尾字卡。
**驗收：** 可編輯字卡文字｜儲存後重生影片頭尾字卡。 **工時：** 6 hrs
**Sprint 1 收尾決策回填（D3 / 來源：[收尾接手清單](../docs/2026-06-07_sprint1-收尾-接手執行清單.md) B-3）：** S-014 目前字卡為 **soft**（無文字/編碼失敗就跳過，[`video.py`](../orchestrator/services/video.py)），但 S-014 驗收把「片頭片尾有字卡」列為 checkbox，兩者不一致。**本 story 決策**：captions 缺漏時給**預設片頭/片尾字卡**（不再靜默跳過），或在 S-014 驗收正式把「字卡為選配」寫清楚——兩擇一，使 captions 有/無都有明確且一致的行為。驗收追加：字卡缺漏時行為明確且與驗收措辭一致。

#### S-028：通知
**對應：** FR-014（+ Should FR-081） **依賴：** S-024, S-025
**要做的事：** Dashboard 內通知（待審批/待上傳/停損/錯誤）；（Should）n8n 接 Telegram 推播。
**驗收：** 事件發生時 Dashboard 有通知｜（Should）Telegram 收到推播。 **工時：** 8 hrs

---

### Sprint 3：收尾打磨 + Phase 2 預留（精簡格式）

#### S-030：錯誤自動重試
**對應：** FR-080 **依賴：** S-003, S-004
**要做的事：** 對暫時性失敗（逾時/抖動）重試 N 次後才告警。 **驗收：** 暫時性失敗會自動重試後才標 error。 **工時：** 6 hrs

#### S-031：硬體告警 + 重型暫緩
**對應：** FR-083 **依賴：** S-026
**要做的事：** 串接 GPU 溫度/VRAM 讀數（nvidia-smi/DCGM）；超閾值 Dashboard 標警示並暫緩派發重型工作。 **驗收：** 超閾值有警示且重型工作暫緩。 **工時：** 10 hrs

#### S-032：任務模板
**對應：** FR-082 **依賴：** S-012
**要做的事：** 把常用 DNA 設定存模板，觸發時可套用。 **驗收：** 可存/套用模板。 **工時：** 6 hrs

#### S-033：趨勢爬取強化
**對應：** FR-020/R-002 **依賴：** S-012
**要做的事：** 加官方 Data API 或半人工清單備援，控制頻率。 **驗收：** 爬取來源可切換且穩定。 **工時：** 10 hrs
> **部分已做（2026-09-14，H-7）**：半人工清單備援已落地——`GET/PUT /api/config/keywords`（全域 `system_kv.trend_keywords`）＋每任務自帶 `JobCreate.keywords`（存 `gate_state['_keywords']`，選材優先）。官方 Data API 爬取與頻率控制仍待做。

#### S-034：Phase 2 介面預留（不實作）
**對應：** FR-041/056/062（☆） **依賴：** -
**要做的事：** 在 packaging 預留上傳自動化擴充點、在封面 service 預留樣式庫擴充點、在 music service 預留分軌擴充點（僅設計接口，不實作）。 **驗收：** 三處擴充點有清楚介面與 TODO 標註。 **工時：** 12 hrs

---

### Sprint 增補（v1.1 新增/調整）

---

#### S-000：安裝與設定 ComfyUI（Sprint 0，最先做）
**對應：** A-001 **依賴：** 無 **被依賴：** S-003, S-013, S-015
**要做的事：**（D-036 原生方案）在工作站獨立目錄 git clone ComfyUI，建**獨立 Python 3.12 venv**（勿用系統 3.14），裝 PyTorch（cu13x，對應 RTX PRO 6000 Blackwell；驅動 595/CUDA 13.2 已支援）+ ComfyUI 相依；寫 **systemd service** 開機自啟並以 `--listen 0.0.0.0` 對區網開放、開防火牆 8188；裝好圖/影片/音樂所需自訂節點與模型（音樂模型如 ACE-Step 屬冷門、需另行評估）；匯入社群 workflow、改用自己的模型後存「API 格式」JSON 到 `workflows/`；於路由表登記各 workflow 與其「單次可生成長度」能力（供 FR-009）。2–3 台機器各自照此安裝、各登記為一個 endpoint。
**驗收：** ComfyUI 以 systemd 常駐、區網他機可連 8188｜可由 client 以 /prompt 觸發並取回輸出（含遠端機走 HTTP /view）｜image/video/music 各至少一張 workflow 存成 API JSON｜路由表已登記模型長度能力。 **工時：** 8 hrs（不含模型下載）

#### S-008：資源治理（並發/用量上限 + 看門狗）（Sprint 0）
**對應：** FR-007, FR-008 **依賴：** S-002 **被依賴：** S-010
**要做的事：** 實作各資源類別（CPU/GPU/記憶體）並發數與用量上限（可設定），超限任務排隊；實作看門狗：每個子程序設逾時，卡死/逾時/異常時強制終止、釋放資源、把任務標 error、清除殭屍程序；提供「系統異常時一鍵釋放全部資源」。
**驗收：** 同時湧入過量任務不卡死（超限排隊）｜逾時任務被自動終止並釋放｜釋放後系統可繼續接新任務｜上限可在 Dashboard 改。 **工時：** 12 hrs

#### S-009：可插拔儲存庫 + init/verify 腳本（Sprint 0）
**對應：** FR-004, FR-015 / D-035 **依賴：** S-002 **被依賴：** S-010, S-013~S-017（產物落地）
**要做的事：** 實作儲存庫資料層（`storage_library` CRUD）；`init(path,label)`：建 `.bgmfactory-library.json` 標記檔 + `projects/`、`_archive/` 結構並登錄 DB；`verify(library)`：冪等掃描補回缺漏資料夾；`resolve_library_for_new_job()`：依 priority 由小到大挑第一個 active 且未近滿的庫，全滿則回錯誤供 Dashboard 提示；`make_project_dir(job)`：庫根/projects/`<建立日期>__<類型>__<J-id>`/{candidates,selected,cover,ready,rejected}；庫離線（路徑不存在/不可寫）標 `offline`。
**驗收：** 接上新路徑跑 init 後結構正確且被系統認得｜verify 能補回被刪的子資料夾｜主庫近滿時新任務改派下一優先庫、全滿則提示｜每支影片夾名為「建立日期__類型__J-id」。 **工時：** 10 hrs

#### S-019：自動保留清理 + 上傳完成標記（Sprint 2）
**對應：** FR-016, FR-063 / D-034 **依賴：** S-002, S-009, S-011（排程）, S-017（打包） **被依賴：** S-026（Dashboard 設定面）
**要做的事：** 「上傳完成」API（API-008）記 `uploaded_at` + 寫稽核 log；保留策略讀寫（API-014）；清理排程（每日一次）依 `retention_config`：rejected 上傳後 N 天、selected 完成後 N 天、final 上傳後 N 天，到期**直接刪除**對應資料夾內檔案，封面/文案/DNA/job.json 永不刪；每次刪除寫稽核 log（任務/層級/檔數/釋放空間）；可整層關閉。
**驗收：** 按「上傳完成」前不清理任何檔｜按下後各層依天數到期刪除｜封面/文案/DNA 永遠保留｜刪除與上傳皆有稽核 log｜天數可調、可整層關閉｜任務 DB rows 永不硬刪。 **工時：** 10 hrs

#### 既有 Story 的 v1.1 增補
- **S-024 + Gate 三模式**：每關加「關閉/手動審批/自動判定」切換；自動判定依 QC/偏離門檻決定通過或退回。驗收：三模式可運作、可切換、上傳前鎖手動。
- **S-014 + 運鏡與元素運動**：加「運鏡幅度」參數（小/大，預設小、構圖固定）；workflow 須讓畫面內物理元素（雪/雨/燭火/蝴蝶/蒸氣）自然移動，且運動**可循環**（首尾幀仍相似）。驗收：運鏡可切換、預設小｜場景大致固定但雪/雨/燭火等元素有自然且可循環的移動，接點不跳動。
- **S-012 / S-015 + 片長依模型能力**：依路由表登記的模型長度能力自動算初始片長並給建議值，可手動覆寫。驗收：切換模型時建議長度隨之變、可覆寫。
- **S-023 + 音樂重複上限**：對素材段套用重用上限（預設≤4 或單位時間次數），主旋律/主體排除。驗收：非主體段不超上限、主體不受限。
- **S-026 + K 線/RWD/輕量收集**：硬體區改 K 線、多時間粒度（30分/時/天/週/月）可切換；後端低頻取樣彙整、前端低頻取結果；整體 Dashboard 做 RWD。驗收：K 線可切粒度｜採集低頻不增負擔｜手機與電腦皆可用可互動。
- **S-034 + 長寬比預留（Shorts）**：影片/封面以參數帶長寬比（預設 16:9，預留 9:16）。驗收：長寬比可由參數切換，Phase 2 接 Shorts 不需改主流程。

---

### 比測台／統一實驗平台（試作；FR-100，S-035~S-041）

產線旁路工具，四頁同條件比測；對齊規劃 `docs/2026-06-19_比測台-統一實驗平台-開發規劃.md`（Phase 0→3、D-A~D-E）。**設計＋計畫，非既成**；先用 `FakeComfy`/`FakeLLM` 開發純邏輯，真生成待 S-000 Step4/5 固化 workflow + seed。每完成一個可驗收單元即 commit、引用對應 FR-100／S-0xx。

- **S-035 後端引擎地基**（本軌起點）：`bench_run`/`bench_result` 資料模型 + alembic migration；`orchestrator/services/bench.py::run_bench`（同條件鎖定→各模型跑一次→落 `storage/_bench/`→算指標→寫庫，**單模型失敗隔離**）；`_bench/` 落點 helper。**驗收：** `FakeComfy` 單元測綠（多模型各跑、同條件鎖定、失敗隔離、影片首尾相似度指標、`_bench` 落點不在任何 `project_dir` 下）｜`_bench/` 天生不被 retention 清（不在 `project_dir`、非 `Asset`）｜比測紀錄 soft delete、不硬刪。
- **S-036 比測 API**：`/api/bench/*`（建/查 run、列 results、從 `comfy_workflow` 選模型），`{data,error}` 格式。
- **S-037 Dashboard 四頁骨架 + 影片頁比較**：四頁切換、輸入三來源、共同條件鎖定、並排比較 + 指標卡（綁 S-026）。
- **S-038 圖/樂頁指標**：圖片評審 role 打分／prompt 貼合；音樂 LUFS／可循環（依賴 S-022）；`seam_gap` formalize 成獨立函式。
- **S-039 從專案提取**：撈**已完成 job**（D-D）的即時詞／DNA／圖影音資源當比測輸入。
- **S-040 重新生成（gen pager）**：四頁 gen1 vs genN 前後對比 + 保留較佳；連續自動重生接停損（`stoploss`）。
- **S-041 選材情報頁**：Web 趨勢（D-A）建熱點清單→命中評分（精準／覆蓋）→主題「展開預覽」（草稿 DNA）→採用主題建 job。

---

## 4. 測試策略

### 4.1 測試範圍

| 類型 | 範圍 | 工具 |
|------|------|------|
| 單元測試 | 時段判定、停損、路由 resolve、QC 偵測 | pytest |
| 整合測試 | ComfyUI/LLM client 對既有服務的成功/失敗 | pytest + 真實內網服務 |
| API 測試 | 每個控制 endpoint 成功/失敗 | curl / httpie / pytest |
| 流程測試 | 一鍵觸發走完七階段 | 手動 Checklist（§4.2） |
| 狀態流轉測試 | gate 待審批 hold/approve/reject、時段以本地時區判定、排程 reload | pytest（docker PG fixture 或抽純決策函式） |

> **逆境原則（D-039）**：有狀態流程除 happy path 外，必測「打開 gate 真停住且不被迴圈撈回」「設定改動當下生效（不需重啟）」「以操作者時鐘判定時段」。happy-path 驗收即使全過仍會出貨 F1/F2/F3 類 bug。

### 4.2 手動測試 Checklist

**核心流程：**
- [ ] 觸發一輪 → 自動產出短測試影片進待上傳夾
- [ ] 開啟「DNA 腳本」關 → 流程停在該關等審批（`awaiting`，**連續輪詢不前進**）；通過後續跑；退回會重產
- [ ] 尖峰時段觸發 → 重型工作等待；切到離峰後續跑
- [ ] 選圖整批不合格 → 自動改 prompt 重生，達上限停下標需人工介入
- [ ] 改排程時間/停用排程 → **不需重啟**即生效（reload）
- [ ] 設台灣 02:00 → 在**本地** 02:00（離峰）觸發並放行重型，非 UTC 02:00

**邊界情況：**
- [ ] ComfyUI 斷線 → 重試後告警，任務不續跑
- [ ] 磁碟空間不足 → 暫停派發新生成、告警，不硬刪
- [ ] 排程到點但上一輪未完成 → 不疊跑
- [ ] 音樂候選全不合格 → 受停損保護，不無限生成

**效能/穩定：**
- [ ] 夜間連跑多支不崩
- [ ] 硬體讀數刷新不阻塞 UI
- [ ] 長時間運行無記憶體洩漏

---

## 5. 部署與上線

### 5.1 執行環境（Docker vs venv 一覽，避免名詞混亂）

本專案有**三個彼此獨立的執行環境**——不同元件、不同 Python 版本、不同部署方式，請勿混用：

| # | 元件 | 部署方式 | Python | 角色 | 啟動方式 |
|---|------|----------|--------|------|----------|
| ① | 編排器 orchestrator ＋ Postgres ＋ n8n | **Docker Compose** | **3.11**（`Dockerfile` 用 `python:3.11-slim`） | 正式長期運行＆本機預設跑法 | `docker compose up`；正式機由 Dockge/systemd 自啟 |
| ② | 編排器「本機開發」venv（**選用**） | **乾淨 venv（非 Docker）** | **3.11**（須與 ① 相同） | 開發便利：`uvicorn --reload` 熱重載、`pytest`、`alembic` | 開發者本機建立，見 §5.1.1 |
| ③ | ComfyUI ×N | **原生安裝 venv（非 Docker）＋ systemd** | **3.12**（D-036） | GPU 生圖／影片／音樂 | 工作站 systemd，`--listen 0.0.0.0`（見 S-000） |

> 外部既有服務（**非本專案部署**，僅以 endpoint 連線）：**LM Studio**（內網 OpenAI 相容，A-002）、選用線上 LLM。

**版本紀律（先前名詞混亂的根源，務必遵守）：**
- 編排器一律 **Python 3.11**（① Docker 與 ② 本機 venv 都是 3.11，兩者要一致）。
- ComfyUI 一律 **Python 3.12 原生 venv**（D-036）。
- **系統預設的 Python 3.14，①②③ 都不要用**：編排器的 `asyncpg`/`librosa` 在 3.14 無 wheel；ComfyUI 自訂節點在 3.14 會壞。
- ② 只是開發便利、**不是部署目標**；正式部署一律走 ① 的 Docker。

#### 5.1.1 建立編排器本機開發 venv（②，免 sudo）
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh     # 裝 uv（standalone，不碰系統 Python）
uv venv --python 3.11 .venv                          # 取得 standalone 3.11 並建乾淨 venv
uv pip install -r requirements.txt                   # 裝相依
.venv/bin/python -m pytest                           # 驗證（純函式測試，免外部服務）
uvicorn orchestrator.main:app --reload --port 3500   # 跑編排器（需先備 .env，見 §5.2）
```
> 需對真實 DB 跑 `alembic`/整合測試時，用 ① 的 Docker Postgres，或 `docker compose run --rm orchestrator alembic upgrade head`（不必在本機裝 Postgres）。

#### 5.1.2 位址
| 環境 | 用途 | 位址 | 注意 |
|------|------|------|------|
| 本地開發 | 開發測試 | localhost | 連內網 ComfyUI/LM Studio |
| 正式（本機） | 長期運行 | 內網主機 | Docker Compose/Dockge + systemd 自啟 |

### 5.2 環境變數
| 變數 | 說明 | 範例 | 必填 |
|------|------|------|------|
| DATABASE_URL | Postgres 連線（**獨立庫**，C-006） | postgres://user:pw@host:5432/bgm | ✓ |
| PORT | 後端對外端口（本專案範圍 3500–3599） | 3500 | ✓ |
| COMFY_ENDPOINTS | ComfyUI endpoint 清單（逗號分隔） | http://192.168.1.60:8188,http://192.168.1.61:8188 | ✓ |
| LMSTUDIO_ENDPOINT | LM Studio 內網位址 | http://192.168.1.50:1234 | ✓ |
| STORAGE_ROOT | 預設主儲存庫根（啟動時若無則自動 init；其餘庫於 DB/Dashboard 管理，D-035） | ./storage | ✓ |
| N8N_WEBHOOK_URL | n8n 通知 webhook | http://n8n:5678/webhook/notify | ✗ |
| TELEGRAM_BOT_TOKEN | Telegram 通知（Should） | - | ✗ |

### 5.3 上線 Checklist
- [ ] 所有 Sprint 0–2 Story 驗收通過
- [ ] 手動測試 Checklist 全過
- [ ] migration 在正式庫執行成功、rollback 已驗
- [ ] 環境變數設定完成、ComfyUI/LM Studio 連線正常
- [ ] 時段窗/Gate/停損/排程預設值符合作息
- [ ] 回滾方案確認（migration down + 舊版 code）

---

## 6. 變更紀錄
| 日期 | 版本 | 變更內容 | 影響範圍 | 變更者 |
|------|------|----------|----------|--------|
| 2026-06-03 | v1.0 | 初版 | - | 規劃 |
| 2026-06-03 | v1.1 | 增補：DODO 定位、Gate 三模式、片長依模型能力、運鏡幅度、音樂重複上限、K線/RWD/輕量收集、CPU 上限+看門狗、Shorts 長寬比預留、端口 3500/資源隔離、ComfyUI 安裝(S-000)、並行開發軌道、dev-log 規則 | 全文件 | 規劃 |
| 2026-06-05 | v1.1 | 前端視覺對齊新設計（bgm-factory-console.html，淺色儀表盤）：更新設計決策 §7 色票/字體與 §3.2 色彩、各處檔名引用、Q-003、新增 D-033 | 設計決策手冊 §3.2/§7、開發手冊 §1、產品規格書 §8、CLAUDE.md | 規劃 |
| 2026-06-06 | v1.2 | 新增可插拔儲存庫（D-035/FR-015/S-009/storage_library 表）、自動保留與清理（D-034/FR-016/S-019/retention_config 表）、上傳完成標記（FR-063/API-008）、ComfyUI 原生部署（D-036/更新 S-000）；修訂 NG-008（任務只封存、媒體檔可依策略刪除但全程記錄）；video_job 加 library_id/uploaded_at；新增 API-008/014/040/041 | 三份規格書 + CLAUDE.md | 規劃 |
| 2026-06-06 | v1.3 | §5.1 改寫為「執行環境矩陣」：明確區分 ①編排器=Docker(3.11)、②本機開發=乾淨 3.11 venv(uv 建)、③ComfyUI=原生 3.12 venv，並立版本紀律（系統 3.14 皆不可用），解決 Docker/venv 名詞混亂；同步更新 CLAUDE.md Commands | 開發手冊 §5.1、CLAUDE.md | 開發 |
| 2026-06-06 | v1.4 | 回填 S-010~012 修補方案的**規格/設計缺口**：設計手冊新增 job_status 狀態語意表與不變式（§6.1）、D-037 時區基準/D-038 狀態語意單一真相/D-039 驗收逆境條款；S-006/S-010/S-011 驗收加逆境條款；§4 測試策略加狀態流轉測試與逆境原則；CLAUDE.md 補 TIMEZONE 與兩條決策/Gotcha。對應 docs 修補方案（F1~F4） | 設計手冊 §6/§8、開發手冊 S-006/010/011/§4/§6、CLAUDE.md | 開發 |
| 2026-06-06 | v1.5 | 新增 D-040「變更範圍紀律」（不順手改範圍外的東西）：CLAUDE.md 開發紀律加對應規則。源自 G4 順手修 FK 雖正確、卻留下孤兒 check_gate 與冗餘欄的教訓 | 設計手冊 §8、CLAUDE.md | 開發 |
