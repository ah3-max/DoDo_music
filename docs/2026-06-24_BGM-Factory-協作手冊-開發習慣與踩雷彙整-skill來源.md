# BGM Factory — AI 協作手冊（開發習慣 × 我做不好的點 × 踩雷地圖）

> **這份文件的用途**：彙整本專案歷次開發累積的「操作者的開發習慣與紀律、AI（Claude）反覆做不好被指正的點、以及技術踩雷地圖」，**設計給下一個 AI 直接讀**，或交由另一個 AI 轉成 Claude Code **skill / 手冊**。
> **怎麼用**：開工前先讀本檔 + `CLAUDE.md` + 對應 spec 三書。本檔是「行為規範與避坑清單」，不是程式規格；規格仍以 `spec/` 三書與 `CLAUDE.md` 的 Gotchas/Key Decisions 為準。
> **來源**：memory feedback 記憶、`dev-log/`（錯誤事後紀錄）、`docs/`（規劃與維護紀錄）、`CLAUDE.md`。日期截至 2026-06-24。

---

## 第一部分：操作者的開發習慣與互動紀律（最高優先，違反必被指正）

### A1. 實作前一律先規劃、取得同意才動手（plan-before-execute）
- **規則**：**任何寫檔（Edit/Write）之前**都要先呈「問題 + 根因 + 打算怎麼改」，經操作者同意才動手。**不限重大改動**——即使是「看起來很小、很明確、已診斷出根因」的一兩行 CSS/bugfix 也一樣。
- **可以先做的（唯讀調查）**：讀檔、grep、截圖、查資料、跑唯讀指令、診斷根因。**一旦要寫檔就先停下取得同意。**
- **同一 Sprint 內已確認的 Story 可連續做**，不必每個 Story 重新問。
- **踩雷實例（2026-06-18）**：修 dashboard 桌機破版，診斷完**直接改了 CSS** 才回報 → 被指正。教訓：唯讀診斷 OK，動手寫檔前必須先規劃等同意。
- **為什麼**：操作者是單一經營者/開發者，重視「可維護、可承受邏輯壓力」而非只求跑通；架構決策他要親自把關。

### A2. 「等等／待會／先產出 X」≠「立刻做下一步」
- **踩雷實例（2026-06-19, Step 4.5）**：操作者說「等等的實作就要把 step4 做完」是**預告將來**的階段，AI 卻誤解為「立刻動手」，更新計畫文件後**未再確認就直接實作**（複製 4 個 workflow、改 `music.py`、加測試、跑 pytest）→ 越界、違反 A1。
- **規則**：指示限定當步（如「重新產出這份檔案」）時，**只做該步**；含「等等/待會/接下來要…」的句子是預告，不是立即執行令。動手前再取得一次明確的 go。

### A3. 全程繁體中文
- 與操作者溝通、**AskUserQuestion 的問題與選項標籤/說明**、專案文件、規格、commit、dev-log 一律繁體中文。
- 技術識別字（status 值、函式名、檔名、FR/S/D 編號）保留原文即可。
- **踩雷實例（2026-06-19）**：用英文發 AskUserQuestion，被打斷要求「用中文再問一次」。

### A4. 單一任務＝單一範圍，不順手改範圍外的東西（D-040）
- 只改當前任務宣告範圍內的程式。途中發現的其他問題（bug／壞味道／死碼）一律**另記追蹤**（docs 追蹤項或 dev-log）後回報，**不併進當前改動**。
- **為什麼**：範圍外的「順手修」會逃過當前任務的審查/驗收、可能無聲引入新債（例：修補時順手改 ORM FK，雖正確卻留下孤兒 `check_gate` 與冗餘欄），也讓 diff／回滾更難。
- **唯一例外**：該問題確實**擋住**當前任務時，才就地做**最小**修正，並在改動說明與驗收中**明列該外掛修正＋其自身測試/驗收**，不可埋進去。
- 本 session 即有 spawn_task 把範圍外問題另開背景任務的慣例（如節點 GPU 進趨勢的 chip）。

### A5. 規劃寫成「自含、可交接給下一個 AI／session」的文件（handoff-plan-format）
本專案是**多 session 平行開發**，規劃常由另一個 session/AI 執行。產出規劃時務必自含、免接手者重啟探索。**三要素 + 兩附件**：
1. **要做什麼**
2. **最後檢查的目標**（驗收 / 測試）
3. **實作細節**（改哪個檔/函式/簽名/邊界/陷阱）
- 附「**現況快照**」：**引用真實行號**（動工前先查證現有碼，不憑記憶寫缺口位置）。
- 附「**範圍劃界**」：哪些不在本任務（呼應 A4 / D-040）。
- 格式範本＝`docs/2026-06-18_S-024-Gate引擎完整版-接手執行計畫.md`：硬性範圍邊界 → 現況快照(行號) → 缺口清單 → 逐項細節 → 凍結契約/不變式 → 測試要求（回歸不可紅 + 新增 + 逆境 D-039）→ 驗收 checkbox → 接手者回填欄。

### A6. docs/ 與 dev-log/ 分工（不可混放）
- **`dev-log/`**：**錯誤事後紀錄**。每次發現錯誤即建檔，固定三段：(1) 發生什麼錯、(2) 做了哪些嘗試與結果、(3) 根因與日後如何維護/避免重演。命名 `YYYY-MM-DD_主題.md`。
- **`docs/`**：**事前規劃 / 修補方案 / 可維護性評估 / 長期維護紀錄**。命名 `YYYY-MM-DD_主題.md`，並在 `docs/README.md` 索引表加一行。
- 新文件記得**同步更新對應 README 索引**。

### A7. 每個 Story 完成後 commit 一次，message 引用 ID
- 粒度＝「一個可驗收的工作單元」，不以行數/檔案數計。
- commit message 引用對應 `FR-xxx` 與 `S-xxx`（必要時加 `D-xxx`）。
- 決策一經拍板，**立即在所有相關記錄處同步**：計畫文件 + spec 三書 + Decision Log + CLAUDE.md + 記憶，不留跨文件漂移。**記錄動作不要早於決策定案**（踩雷：Step4.5 在「走 B 案」拍板前就把記憶寫成 A 案 → 記錯）。

---

## 第二部分：AI（Claude）反覆做不好、被操作者叼過的點

> 這是「行為紅線」清單。下一個 AI 把這幾條當成自我檢查表，每次回報前過一遍。

| # | 反覆犯的錯 | 正確作法 |
|---|-----------|----------|
| B1 | **診斷完就直接改檔**（自認「很明顯」） | 唯讀診斷後**先呈方案等同意**，再寫檔（A1） |
| B2 | **把「等等要做 X」當成「現在做 X」**而越界實作 | 指示限定當步就只做當步；預告句不是執行令（A2） |
| B3 | **用英文跟操作者互動 / 發英文選項** | 全程繁體中文，含 AskUserQuestion（A3） |
| B4 | **順手修範圍外問題**併進當前 diff | 另記追蹤後回報，不併入；真擋路才做最小例外並明列（A4 / D-040） |
| B5 | **宣稱「已驗證／已單元測試」但其實沒測** | 「✅ 寫好 ≠ ✅ 驗過」。聲稱驗過＝必須真的有對應測試或真跑佐證（見 B5 詳述） |
| B6 | **憑記憶寫缺口位置/行號**，沒查證現有碼 | 動工前先 grep/讀檔查證，引用真實行號（A5） |
| B7 | **跨文件漂移**：決策變了只改一處 | 一處拍板、全處同步；記錄不早於定案（A7） |
| B8 | **換模型/固化新 workflow 不核對節點契約**，override 靜默失效 | 拿真 JSON 的 `class_type`/欄位名對照 `_build_*_overrides`，補單元測鎖欄位名（見 C3） |

### B5 詳述：「碼 ≠ 驗」是本專案最痛的教訓
- **踩雷實例（S-016, 2026-06-07）**：`music.py` 一被執行就因 ffmpeg 回傳值 tuple 解包崩潰，但 **S-013~016「寫好但從未執行」**——沒有 routing/workflow seed、沒有整合測試，主迴圈跑到生圖就 `RoutingError` 標 error，根本走不到音樂階段；`pytest` 也全綠，因為**沒有任何測試 import/執行 `music.py`**。錯誤被「從未實跑」完全掩蓋。
- **踩雷實例（S-026 hardware, 2026-06-19）**：commit message 誤稱 `_aggregate`「已單元驗證」，實際**零測試** → 合規審查抓出，事後補 `tests/test_hardware.py` 才坐實。
- **規則**：
  1. 不要只信 happy-path 綠燈；**靜態錯誤在 happy-path 無從暴露**。
  2. 聲稱「已驗證」前先問：有對應的單元測試嗎？有真跑佐證嗎？沒有就**據實說「寫好、未驗」**。
  3. 新寫的 handler/純函式至少補單元測；跨模組行為補 mock/整合測試（本專案用 throwaway PG + FakeComfy）。

---

## 第三部分：技術踩雷地圖（依主題，含根因＋避免重演）

> 與 `CLAUDE.md` 的 Gotchas 互補：CLAUDE.md 是精煉版規則，本節保留「踩雷脈絡＋根因」供理解與舉一反三。

### C1. 資料庫 / Alembic migration
- **PG enum 同交易不可用新值**：新增 PG enum 值又要在**同一次 `upgrade head`** 內用它（如回填）→ `UnsafeNewEnumValueUsageError`。alembic 預設整個 `upgrade head` 同一交易，**僅拆成兩個 migration 不夠**。鐵則：**加值那支必包 `op.get_context().autocommit_block()`** 即時提交（見 0003/0004 + dev-log 2026-06-19 uploaded §5）。
- **JSONB / server_default 語法**：建表時 JSONB 預設值寫法不對會在真 PG 炸（`invalid input syntax for type json`）；ORM 與 migration 的 default 要一致，否則漂移。**驗證務必對真 PG 跑**，不要只信 SQLite/autogenerate。
- **互指 FK 的 sort cycle**：`video_job` ↔ `dna_script` 互有 FK → alembic dependency sort 出 `SAWarning` 警告（執行仍正確，因 0001 已手排順序）。根治＝移除冗餘 forward FK，但屬另案。
- **驗 migration 一律用 throwaway PG**：`docker run --rm postgres:16-alpine` + **顯式 `DATABASE_URL=<throwaway>`** 跑 `alembic upgrade head`／`downgrade -1`／re-upgrade。本專案 `migrations/env.py` 優先讀 `DATABASE_URL` env，`alembic.ini` 只有假 placeholder → **沒設 env 才安全是錯覺，務必顯式設**，避免誤連正式庫。

### C2. 任務狀態語意（job_status）——本專案最易漂移的設計點
- **「暫停/等待人工」絕不可用 `status=queue`**：主迴圈只撈 `queue`，會被立刻撈回續跑、繞過 gate。gate 待審批用 `awaiting`，approve/reject 設回 `queue`（D-038）。
- **「待上傳」唯一語意＝`status==ready`**；操作者按「上傳完成」即轉終態 `uploaded`（D-041，記 `uploaded_at` 同時 `ready→uploaded`）。主迴圈不撈、advance 跳過、不計佇列深度；retention 仍靠 `uploaded_at` 計時。**勿在查詢層補 `uploaded_at IS NULL` 過濾**（狀態轉移已根治，補過濾＝第二份漂移源）。
- **新增任何「待辦/終態」狀態，務必同步五處，缺一即漂移**（dev-log 2026-06-19 uploaded §3）：
  1. 狀態定義（spec §6.1 狀態表 + enum）
  2. 主迴圈撈取條件
  3. `advance`/狀態機轉移
  4. `scheduler` 佇列深度排除集合 `_QUEUE_DEPTH_EXCLUDE`
  5. 任何衍生分類/通知/Dashboard 列表
- **soft delete 鐵則**：任務紀錄刪除一律 soft（`status→archived`），**絕不寫硬刪 SQL**（NG-008）。**例外**：媒體檔依保留策略（D-034）到期由清理腳本直接刪，每次必寫稽核 log；封面/文案/DNA 永不刪。

### C3. ComfyUI workflow 契約（換模型最常炸）
- **`_build_*_overrides` 是「程式對 workflow 的隱性契約」**：靠「節點 `class_type` + 欄位名」搜尋並塞值。placeholder 用通用名（`CLIPTextEncode`/`text`），真模型節點名/欄位各異（ACE＝`TextEncodeAceStepAudio1.5`/`tags`，且吃結構化 `bpm`/`keyscale`）→ 固化真 workflow 時若不核對，**override 靜默失效（沒塞進去也不拋例外）**。
- **維護準則**：**每次換生成模型 / 固化新 workflow，必拿真 JSON 的 `class_type` 與欄位名對照 `_build_*_overrides`，並補單元測鎖定欄位名**（曾鎖 `tags`/`bpm`/`keyscale`，防日後誤改回 `text`）。
- **受限 COMBO 欄不可塞自由文字**：把不受控的 LLM 自由文字（DNA `key`）直接塞 ComfyUI 受限 COMBO 欄（ACE `keyscale`）→ 大小寫/格式不符即 `value_not_in_list`。解法＝**正規化 + 對照合法清單驗證**（`_normalize_keyscale` 對 ACE 34 合法值；對應不到留預設）。合法清單來源＝ComfyUI `comfy_extras/nodes_ace.py`（object_info 不開放該清單）。
- **遠端產物走 HTTP 取回**：ComfyUI 輸出在它自己的 output；**務必由 client 經 HTTP `/view` 取回複製進專案夾**，不可假設/依賴本機路徑（D-030）。

### C4. ComfyUI 部署環境
- **獨立 Python 3.12 venv**：ComfyUI 用獨立 3.12 venv + systemd + `--listen 0.0.0.0`，**勿用系統 Python 3.14**（自訂節點會壞）（D-036）。
- **節點 seed 的部署順序**（2026-06-24 踩雷）：`_seed_comfy_nodes`（`main.py`）在啟動 lifespan 跑且需 `comfy_node` 表已存在。若先 `up -d`（容器啟動、表還沒建）後 `alembic upgrade head` → seed `UndefinedTableError` 被 lifespan 的 try/except **吞成 warning** → 生成節點列留空。
  - **正解**：「**先 `alembic upgrade head` 再 `docker compose up -d`**」，或「`up -d` + migrate 後**再 `docker compose restart orchestrator`** 一次」（seed 有 exists 判斷可安全重跑）。

### C5. LM Studio / LLM
- **預設只綁 localhost**：需在 LM Studio 開「Serve on Local Network」綁 0.0.0.0，否則 Docker/他機連不到。實際位址 `http://192.168.1.216:1234`。
- **LLM 呼叫一律經 `clients/llm.chat(role, ...)`**，不在程式裡寫死模型名；換模型/角色只改路由表與角色登錄表（D-005）。
- **隱患 E1**：推理型模型（如 gemma reasoning）會把推理放 `reasoning_content`，而 `llm.py` 只讀 `content` → 需吐 JSON 的角色可能被污染/收不到。換模型時留意。

### C6. 前端 / Dashboard
- **CSS Grid 子元素數要對齊「欄數×可見列數」**（2026-06-18 踩雷）：放進 grid 容器但其實是 overlay 的元素（遮罩 scrim/彈窗/toast），**base style 預設就要脫離排版流**（`position:fixed/absolute` 或 `display:none`），不要只在某 media query 內才脫流——桌機/預設狀態同樣會被它佔格子破版。
- **改 RWD 版面，桌機與手機兩種寬度都要截圖驗收**（headless chrome 即可），不要只測有改到的那一端。
- **硬體監控採集低頻 + 快取**（D-026/D-027）：不可高頻輪詢；離頁即停輪詢。

### C7. 多 session 平行 / git
- **session 起始的 gitStatus 是快照**（系統明示「will not update during the conversation」），與即時狀態可能嚴重不符——拿它當真會誤判。要看現況請當下跑 `git status`。
- **多 session 共享同一 working tree 會互相踩踏**：建議各自用 `git worktree`（獨立工作目錄、共享 repo）或獨立 clone。本工具有 `isolation: "worktree"` 可用。
- **新建檔前先查 untracked（`??`）清單**：確認路徑沒有既存 untracked 檔，避免覆蓋未追蹤的他軌工作。
- **commit 須精準 `git add` 自軌檔**，勿掃進別軌 WIP。
- **前端共改檔用字串錨點改動**（dashboard 常被多 session 同時改），降低衝突。

### C8. 環境 / 網路
- **下載大檔（ComfyUI 工作站 192.168.1.216）**：① HF/CDN 對**單一連線限速**（單 wget ~2.9MB/s，多條聚合 ~10.7MB/s）→ **一律平行**（`xargs -P 6`）；② 單連線下久了會**僵死**（卡 0MB/s 但外網正常）→ **逐連線逾時 + 外圈續傳重連看門狗**（`wget -c --timeout=45 --read-timeout=45 --tries=1` + while 迴圈偵測未完成檔重抓；`-c` 斷點續傳，砍掉重連完全安全）。複用 `/tmp/s000_resume.sh`。量速度時 HF `resolve` 是 302，curl 必加 `-L`。
- **docker build apt 403**：建置路徑上的透通代理會攔 HTTP(80) 套件下載回 403（索引請求不被擋，易誤判），HTTPS(443) 正常。遇套件 403 先用主機 `curl` 分測 HTTP/HTTPS 與索引/實體檔，是則改 HTTPS 鏡像，別卡在沙箱/build network。
- **時區**：時段窗/排程一律用 `TIMEZONE`（預設 Asia/Taipei）**本地時間**判定，非 UTC。用 `datetime.now(timezone.utc)`／`CronTrigger(timezone=...)` 務必換算回本地（D-037）。
- **容器以 root 寫掛載的 `./storage`** → 產物 `root:root`，主機使用者後續讀寫/清理可能遇權限問題（追蹤項，未修）。

### C9. 生成內容規則（產品語意，易被忽略）
- 影片片段間/歌間**硬切不淡化**，只整片頭尾淡入淡出（D-010/D-011/NG-009）。
- 首尾幀相似度未過門檻**不可硬切**（會看出接縫）；運鏡小幅度、構圖固定，但畫面內元素（雪/雨/燭火/蝴蝶/蒸氣）要有**可循環**物理移動（不可破壞首尾幀相似，D-022/D-024）。
- 每個自迭代迴圈**必設停損**（次數+時間），避免無限燒共用 GPU（D-014）。
- 重型 GPU 任務先過 `can_run(task_class, now)` 時段檢查，尖峰讓位；但**互動級重生**（操作者在 Dashboard 按的）即使尖峰也允許。
- 派發前先過並發/用量上限；長時間無回應子程序由看門狗強制終止釋放（FR-007/008，避免一次湧入卡死）。
- 排程到點若上一輪未完成**不可疊跑**。

---

## 第四部分：建議的 skill 化方式（給轉換的 AI）

若要把本檔做成 Claude Code skill，建議：
- **觸發時機（description）**：在 BGM Factory 專案開始任何開發/修補任務時、或要寫檔/commit/部署/換模型/改 migration 前載入。
- **核心拆成「行為守則」與「避坑檢查清單」兩塊**：
  - 行為守則＝第一、二部分（最高優先；尤其 A1 plan-before-execute、A2 別越界、A3 中文、A4 單一範圍、B5 碼≠驗）。
  - 避坑清單＝第三部分，可做成「動作 → 對應要檢查的雷」對照（如「要改 migration → 看 C1」「要換模型/固化 workflow → 看 C3」「要部署 → 看 C4」「要改 RWD → 看 C6」）。
- **保留可驗證的指令片段**（throwaway PG 驗 migration、headless chrome 雙寬度截圖、`/tmp/s000_resume.sh` 下載看門狗），讓接手者能直接套用。
- 與既有 `CLAUDE.md` 不重複造輪：skill 指向 CLAUDE.md 的 Gotchas/Key Decisions 與 spec 三書為權威，本檔提供「為什麼/踩雷脈絡」。
