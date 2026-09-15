# BGM Factory — 本地背景音樂影片自動產線

本檔僅含本專案特有資訊，補充全域 `~/.claude/CLAUDE.md`（通用開發規則不在此重複）。

## Commands
```bash
docker compose up -d            # 部署/正式：起 orchestrator(3.11 容器) + Postgres + n8n
# 本機開發 venv（選用，須 Python 3.11，勿用系統 3.14；詳見開發手冊 §5.1）：
uv venv --python 3.11 .venv && uv pip install -r requirements.txt
uvicorn orchestrator.main:app --reload --port 3500   # 本地開發跑後端（端口 3500）
alembic upgrade head            # 套用 DB migration
alembic downgrade -1            # 回滾一版
.venv/bin/python -m pytest      # 跑測試（用本機 3.11 venv）
```
> 執行環境分三種，勿混用：①編排器=Docker(3.11)、②本機開發=3.11 venv、③ComfyUI=原生3.12 venv。見開發手冊 §5.1。

## Stack
- 編排器/後端：Python 3.11+ / FastAPI（控制 API + 七階段狀態機）
- 排程：APScheduler（行程內）；串接/通知：n8n
- 資料庫：PostgreSQL 16（沿用 Dockge 既有堆疊）
- 生成：ComfyUI ×N（外部服務，workflow JSON 驅動）
- 大腦 LLM：LM Studio 內網（OpenAI 相容）+ 可選線上
- 媒體：ffmpeg；音檔 QC：librosa/essentia；疊字：Pillow
- 前端：vanilla HTML/JS（bgm-factory-console.html，淺色儀表盤/RWD），由 FastAPI 提供靜態頁

## Structure
```
orchestrator/   # FastAPI：main, statemachine, scheduler, api/, services/, clients/, gates, stoploss, routing, qc/
workflows/      # ComfyUI workflow JSON（image/video/music），由路由表引用
prompts/        # 各 LLM 角色 system prompt 範本
dashboard/      # 前端靜態頁（bgm-factory-console.html，淺色儀表盤/RWD）
storage/        # 預設主儲存庫（可掛多庫，D-035）：.bgmfactory-library.json + projects/<建立日期__類型__J-id>/{candidates,selected,cover,ready,rejected}
migrations/
```

## Architecture
編排器是大腦：以七階段狀態機（選材→DNA→生圖選圖→圖生影片→音樂製作→文案→待上傳）驅動，每步呼叫 LM Studio（角色）或 ComfyUI（workflow）並讀寫 Postgres 任務庫。模組間不互呼，一律透過任務庫這個單一真相溝通；Dashboard 與後端程式分開、共用此庫。

## Conventions
- 控制 API：`/api/jobs`, `/api/config/*`, `/api/providers`, `/api/roles`, `/api/routes`
- 回應格式：`{ data, error? }`
- 任務 id：人類可讀 `J-####`（非純 UUID）
- 換模型/分機/換角色：只改路由表與角色登錄表，**不動主流程程式**
- LLM 呼叫一律經 `clients/llm.chat(role, ...)`，不在程式裡寫死模型名
- ComfyUI 呼叫一律經 `clients/comfy.submit(endpoint, workflow_json, ...)`

## Environment Variables
```
DATABASE_URL=        # 必填，Postgres 連線（獨立庫，勿與他專案共用）
PORT=3500            # 必填，後端端口（本專案範圍 3500-3599）
COMFY_ENDPOINTS=     # 必填，ComfyUI endpoint 清單（逗號分隔，多機=多 endpoint）
LMSTUDIO_ENDPOINT=   # 必填，LM Studio 內網位址（須在 LM Studio 開「Serve on Local Network」綁 0.0.0.0）
STORAGE_ROOT=        # 必填，預設主儲存庫根（無則啟動時自動 init；其餘庫於 DB/Dashboard 管理，D-035）
N8N_WEBHOOK_URL=     # 選填，通知 webhook
TELEGRAM_BOT_TOKEN=  # 選填（Should），Telegram 通知
TIMEZONE=            # 選填，預設 Asia/Taipei；排程與時段窗的本地時區基準（D-037），非 UTC
```

## Spec Files
完整規格在 `spec/`：
- `spec-bgm-factory-產品規格書.md` — 需求(FR)、角色、流程、非目標
- `spec-bgm-factory-設計決策手冊.md` — IA、wireframe、資料模型、API、Decision Log(D-xxx)
- `spec-bgm-factory-開發執行手冊.md` — Story(S-xxx)、Sprint、測試 Checklist

開工前先讀對應規格；commit 引用需求 ID（FR-xxx）與 Story ID（S-xxx）。

## Key Decisions（影響日常開發者）
- 音樂純本地、不用雲端付費（C-001）；大腦 LLM 才可插拔本地+線上（D-004）
- 模型/機器靠路由表解耦，主流程零改動（D-005）
- 影片片段間/歌間「硬切不淡化」，只整片頭尾淡入淡出（D-010/D-011/NG-009）
- Gate（要不要等人點頭）與時段窗（何時能用多少資源）是兩種獨立機制（D-012）
- 每個自迭代迴圈必設停損（次數+時間），避免無限燒共用 GPU（D-014）
- Gate 每關三模式：關閉/手動審批/自動判定（D-021）；片長依模型能力自動初值、可覆寫（D-023）
- 端口固定 3500（範圍 3500-3599）；DB 與資源獨立隔離（D-028/D-029）
- 資源治理：CPU/GPU 並發與用量上限 + 看門狗自動釋放（D-031）；硬體採集低頻+快取（D-026）
- 可插拔儲存庫（Steam-Library 式）：本機/NAS/任意空間接上跑 init 建結構+標記檔；多庫依優先序遞補、近滿提示；每支影片夾＝建立日期__類型__J-id（D-035/FR-015）
- 自動保留清理：媒體檔分層（落選上傳後2天/選用完成後30天/成片上傳後30天）到期直接刪、封面/文案/DNA 永久保留；可調可關、全程稽核 log；「上傳完成」由操作者手動標記（D-034/FR-016/FR-063）
- ComfyUI 原生部署：獨立 Python 3.12 venv + systemd + `--listen 0.0.0.0`，勿用系統 Python 3.14（D-036）
- 時段窗/排程一律用設定時區（`TIMEZONE`，預設 Asia/Taipei）的本地時間判定，非 UTC（D-037）
- 任務狀態 `job_status` 語意以設計手冊 §6.1 狀態表為準：主迴圈只撈 `queue`、gate 待審批用 `awaiting`、Dashboard 列表與排程迴圈同序（priority 小=先）（D-038）
- 影片底片預設靜態圖 clip（`BGM_VIDEO_MODE=static`，不叫 ComfyUI、省 GPU），動態 i2v 為可選（`=wan`）；static 首尾幀相似度恆過（D-043）

## 開發紀律（本專案特有）
- **目標不只是「能跑」**：每個決定都要從「可維護、可承受邏輯壓力」角度出發，而非只求跑通。
- **錯誤即寫開發者日誌（dev-log）**：執行/開發中發現錯誤時，於 `dev-log/` 記錄：(1) 發生什麼錯、(2) 做了哪些嘗試與結果、(3) 根因與日後如何持續維護/避免重演。修「能跑」的當下要同時想「日後怎麼維護」。
- **多 session 平行**：Sprint 0 完成後依開發手冊 §2.4 軌道分 session 平行開發；介面契約（DB 欄位、API shape）凍結後各軌道用 stub 各自推進，互不阻塞。
- **不順手改範圍外的東西（單一任務＝單一範圍）**：只改當前任務宣告範圍內的程式；途中發現的其他問題（bug／壞味道／死碼）一律**另記追蹤**（docs 追蹤項或 dev-log）後回報，**不併進當前改動**。範圍外的「順手修」會逃過當前任務的審查/驗收、可能無聲引入新債（例：修補時順手改 ORM FK，雖正確卻留下孤兒 `check_gate` 與冗餘欄），也讓 diff／回滾更難。**唯一例外**：該問題確實擋住當前任務時才就地做**最小**修正，並在改動說明與驗收中**明列該外掛修正＋其自身驗收/測試**，不可埋進去（D-040）。
- **每個 Story 完成後 commit 一次**：每完成一個 Story（S-xxx）即 commit，commit message 須引用對應的 FR-xxx 與 S-xxx ID。粒度以「一個可驗收的工作單元」為準，不以行數或檔案數計。

## Gotchas
- **任務紀錄**刪除一律 soft（status→archived），絕不寫硬刪 SQL（NG-008）；**但媒體檔**例外——依保留策略（D-034）到期由清理腳本直接刪除，每次必寫稽核 log，封面/文案/DNA 永不刪
- 媒體檔自動清理的計時起點是操作者按「上傳完成」（uploaded_at）；未標記前不清任何檔（FR-063）
- ComfyUI 用獨立 Python 3.12 venv，**勿用系統 Python 3.14**（自訂節點會壞）；遠端機器產物一律走 HTTP /view 取回，不可假設本機路徑（D-030/D-036）
- LM Studio 預設只綁 localhost，需開「Serve on Local Network」否則 Docker/他機連不到
- 重型 GPU 任務要先過 `can_run(task_class, now)` 時段檢查，尖峰要讓位
- 互動級重生（操作者在 Dashboard 按的）即使尖峰也允許
- 首尾幀相似度未過門檻不可硬切（會看出接縫）
- 排程到點若上一輪未完成不可疊跑
- **狀態語意**：「暫停/等待人工」一律不可用 `status=queue`（主迴圈只撈 queue，會被立刻撈回續跑、繞過 gate）；gate 待審批用 `awaiting`、approve/reject 設回 `queue`（D-038，見 docs 修補方案 F2）
- **「待上傳」唯一語意＝`status==ready`**；操作者按「上傳完成」即轉終態 `uploaded`（D-041：記 `uploaded_at` 同時 `ready→uploaded`）。主迴圈不撈、advance 跳過、不計佇列深度；retention 仍靠 `uploaded_at` 計時。勿在查詢層補 `uploaded_at IS NULL` 過濾（狀態轉移已根治，補過濾＝第二份漂移源）
- 新增 PG enum 值又要在 migration 內用它（如回填）：加值那支必包 `op.get_context().autocommit_block()`——alembic 預設整個 `upgrade head` 同一交易，僅拆兩個 migration 不夠，否則 `UnsafeNewEnumValueUsageError`（見 0003/0004、0010 + dev-log 2026-06-19 uploaded §5）
- **停損計數持久化**（階段三）：計數存 `video_job.gate_state["_stoploss"]`（JSONB，重指派才 dirty），`advance_job` 推進前 `hydrate`、狀態轉移前 `snapshot`；容器重啟不歸零。`gate_state` 內 **`_` 前綴為保留鍵（`_stoploss`、`_keywords`），非 gate**；前端只迭代 `GATE_KEYS`，勿把它們當 gate 顯示（H-7 每任務自帶關鍵字存 `_keywords`）
- **dna gate 已有停損**（階段三，enum 值 `dna`，migration 0010）：dna auto reject 也受次數/時間上限，不再無限退回；`GATE_LOOP={"img":"selection","music":"qc","dna":"dna"}`
- **部署順序**：節點 seed（`_seed_comfy_nodes`，`main.py`）在啟動 lifespan 跑且需 `comfy_node` 表已存在。務必「**先 `alembic upgrade head` 再 `docker compose up -d`**」，或「`up -d` + migrate 後**再 `docker compose restart orchestrator`** 一次」；否則表未建時 seed 撲空（`UndefinedTableError` 被 lifespan 的 try/except 吞成 warning）→ 生成節點列留空（見 docs 2026-06-24 缺口清單 Bug A）
- 排程/時段窗用 `TIMEZONE` 本地時間，非 UTC：用 `datetime.now(timezone.utc)`／`CronTrigger(timezone=...)` 時務必換算回本地（D-037，見 docs 修補方案 F1）
- ComfyUI 輸出在它自己的 output；務必由 client 取回複製進專案夾，不可直接依賴 ComfyUI output 位置（D-030）
- 一次湧入過多任務會卡死：派發前先過並發/用量上限；長時間無回應的子程序由看門狗強制終止並釋放（FR-007/008）
- 影片運鏡預設小幅度、構圖固定，但畫面內元素（雪/雨/燭火/蝴蝶/蒸氣）要有**可循環**的物理移動（不可破壞首尾幀相似）；音樂段重用預設 ≤4 次，但主旋律/主體不受限（D-022/D-024）
- 前端須 RWD（手機+電腦）且輕量，硬體監控採集不可高頻（D-026/D-027）
