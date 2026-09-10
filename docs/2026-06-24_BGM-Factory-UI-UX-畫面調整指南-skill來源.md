# BGM Factory — UI/UX 與畫面調整指南（給下一個 AI / 可轉 skill）

> **用途**：彙整本專案前端（`dashboard/bgm-factory-console.html`，淺色儀表盤 + RWD）的**視覺規範、互動慣例、實作範式、畫面調整與驗收流程、UI 踩雷地圖**。設計給下一個 AI 直接讀，或轉成 skill。
> **這份是「怎麼動畫面才不出事」的操作手冊**；與 [協作手冊（開發習慣與踩雷彙整）](2026-06-24_BGM-Factory-協作手冊-開發習慣與踩雷彙整-skill來源.md) 互補（那份管整體紀律，這份管前端）。
> **權威來源**：視覺/互動規格以 `spec/spec-bgm-factory-設計決策手冊.md` §3（互動狀態）與 §7（視覺規範 Design Token）為準；本檔提供「實際實作範式＋為什麼＋踩雷脈絡」。日期 2026-06-24。

---

## 0. 動畫面前必記三條（最高優先）

1. **改前端＝寫檔，動手前先呈方案取得同意**（plan-before-execute；唯讀診斷/截圖可先做）。連「一兩行 CSS」也要先講問題＋根因＋打算怎麼改。
2. **改 RWD/版面後，桌機與手機兩種寬度都要截圖驗收**（headless chrome 即可），不要只測有改到的那一端——本專案最痛的 UI bug 就是「只測手機沒測桌機」造成的（見 §6.1）。
3. **單一檔、可能被多 session 同時改**：`dashboard/bgm-factory-console.html` 是單一大檔（~1485 行，HTML+CSS+JS 同檔）。改動用**精準字串錨點**、commit 只 add 本軌，避免吃到別軌 WIP。

---

## 1. 視覺規範（Design Token）— spec §7 權威，已實作於 `:root`

採「儀表盤（calm instrument panel）」**淺色**主題（D-033；取代先前深色終端機方案）。**新增任何畫面一律沿用既有 token，不要自創色碼/字級。**

### 1.1 色彩（CSS 變數，定義於 `bgm-factory-console.html` `:root`，約 L26–43）
品牌色取自頻道徽章：**綠為主色、橘為唯一重點色（僅用於「正在運作/算圖中」）**。

| Token | 色碼 | 用途 |
|------|------|------|
| `--green` / `--green-dark` | `#03873F` / `#02702F` | 主色：完成、可用、focus、主要按鈕 |
| `--green-100` / `--green-050` | `#E7F4EC` / `#F2F9F4` | 主色淺底（選中列、hover、`aria-current` 導覽項） |
| `--orange` / `--orange-dark` | `#EC8209` / `#B45F06` | **唯一重點色**：運作中/算圖中（不要拿來當一般按鈕） |
| `--n0` / `--n50` / `--n100` | `#FFFFFF` / `#F7F9FB` / `#EEF2F6` | 卡片面 / 頁面底 / 淺底 |
| `--n200` / `--n300` | `#E2E8F0` / `#CBD5E1` | 邊框（1px）/ 強調邊框 |
| `--n500` / `--n600` / `--n900` | `#64748B` / `#475569` / `#0F1B2A` | 次要文字 / 一般文字 / 主要文字 |

### 1.2 狀態色票（語意固定，**綁產品語意不可亂用**）
> 綠=完成/可用、橘=運作中、藍=排程/等待、灰=閒置/暫停、紅=需處理。

| 狀態 | 底 / 字 |
|------|--------|
| `ok` 完成/待上傳 | `#DCFCE7` / `#15803D` |
| `run` 算圖中 | `#FDF0DD` / `#B45F06` |
| `wait` 排程/等待 | `#DBEAFE` / `#1E40AF` |
| `idle` 閒置/暫停 | `#EEF2F6` / `#475569` |
| `err` 需處理 | `#FEE2E2` / `#B42318` |

對應 `job_status`：`ready/uploaded`→ok、`render`→run、`sched/awaiting`→wait、`paused/archived`→idle、`error`→err。**新增狀態時色票也要對齊**（呼應狀態語意五處同步，見協作手冊 C2）。

### 1.3 字級與字體
| 用途 | 規格 |
|------|------|
| 內文/UI | 14px，`Plus Jakarta Sans`（中文 `Noto Sans TC`） |
| 技術讀數/ID/code | 11–13px，`JetBrains Mono`，**`tabular-nums`**（任務 id、數值對齊用 `.mono`） |
| 區塊標題 h1 | 23px / 700 |

- **數字一律 `font-variant-numeric:tabular-nums`**（避免讀數跳動）；任務 id、延遲毫秒、用量百分比都走 `.mono`。

### 1.4 圓角 / 陰影 / 密度
- 圓角：`--r-sm 7px`、`--r-md 10px`、`--r-lg 14px`。
- 陰影：**近乎無**（僅 hover 用極淺 `--shadow-sm`）。表面：平面、細邊框（1px `--n200`）、舒適密度。
- 別加重陰影/漸層/玻璃擬態——主題是「冷靜儀表盤」，不是炫技。

---

## 2. 互動狀態規範（spec §3，單人本地工具的取捨）

| 狀態 | 規範 | 為什麼 |
|------|------|--------|
| **載入 Loading** | 各區塊**首次渲染立即以目前 state 畫出，免 skeleton** | 單機本地、資料量小；硬體讀數另走低頻輪詢 |
| **成功 Success** | 設定變更**即時生效並反映 UI**（toggle/slider/下拉立即套用）；觸發/審批寫入 log，**不彈 toast** | 單人工具，log 即足，toast 是噪音 |
| **錯誤 Error** | 後端 API 失敗 → **頂端列紅色狀態文字，不自動消失**；任務層級錯誤 → 該任務 badge 變「需人工介入」+ 進度頁顯示原因 | 錯誤要留痕、可追 |
| **空狀態 Empty** | 給**可行動**的空狀態文案：「目前沒有待審批項目」「目前沒有任務，按『立即觸發一輪』開始」 | 不要只留空白 |
| **確認 Confirmation** | 非破壞性（退回重做）直接執行 + 寫 log；**破壞性/封存才用 Modal 確認**（「確定封存？不會刪檔，僅移出佇列」） | archive 是 soft delete（NG-008），文案要講清不刪檔 |

---

## 3. RWD 規則（D-027：手機+電腦皆可操作、低延遲低耗）

- **斷點**：主斷點 `@media (max-width:860px)`（桌機雙欄 grid → 手機收合單欄 + 漢堡選單 + 半透明遮罩 `.scrim`）；另有 `prefers-reduced-motion` 降動畫。
- **驗收寬度**：桌機 **1440px**、手機 **390px**（headless chrome 截兩張）。
- **版面骨架**：`.app{display:grid;grid-template-columns:244px 1fr}`（左側欄固定 244px + 右主區 1fr）；側欄 `position:sticky;top:0;height:100vh`。
- **overlay 元素（遮罩/彈窗/toast）base style 必 `display:none`**，只在手機 media query 或 JS 狀態 class 才開啟 → 否則桌機會偷吃 grid 格子破版（§6.1 血淚教訓）。

---

## 4. Dashboard 實作範式（沿用，別另起爐灶）

`dashboard/bgm-factory-console.html` 是 **vanilla HTML/JS 單檔**，由 FastAPI 提供靜態頁，**只透過控制 API 讀寫任務庫**（與後端程式分離，D-009）。新增/調整畫面請沿用以下既有模式：

### 4.1 多頁切換 = `switchView(key)` + **render-on-open**
- 切頁時 `renderActive(key)` **每次重新以最新資料渲染**（`switchView` 約 L1374；render-on-open 註解 L1243）。**不要在頁面初始化時一次畫死後就不更新**——切回來要拿最新設定。
- 導覽項用 `aria-current="page"` 標當前頁（樣式 L77–79），不是自訂 class。

### 4.2 輪詢：低頻 + **離頁即停**
- 佇列：`pollTimer = setInterval(fetchJobs, 5000)`（L1408）。
- 硬體即時卡：`_hwTimer = setInterval(_hwRealtime, 10000)`（L1240，註解標 D-027）；**切離任一頁立即 `clearInterval(_hwTimer); _hwTimer=null`**（L1246）。
- **規則**：任何新的輪詢都要(1)低頻、(2)離開該頁就清掉計時器，否則背景一直打後端 + 增加工作站負擔（違反 D-026/D-027）。

### 4.3 媒體預覽：原生標籤 + **onerror 容錯**（媒體會被保留策略清掉）
- 候選圖 `<img loading="lazy" src="/api/jobs/{id}/assets/{aid}/media" onerror="this.remove()">`（L746）。
- 影片/音樂/封面同理：`onerror` 換成「不存在或已過保留期清理」的 `.note` 文案（L755/763/789）——因為媒體檔到期會被 retention 直接刪（D-034），**前端必須假設檔可能不在**，不可裸放會 404 的 `<img>`。
- 串流走後端 Range/206（FastAPI `FileResponse`）；前端只管原生 `<video>/<audio>`。

### 4.4 硬體趨勢圖 = **類股票 K 線**（D-026/S-026）
- 每桶每系列畫「高低條」（min→max 實體 + avg 中線），多系列水平分組偏移；**不是單純 avg 折線**（曾被審查抓到實作成折線，已改 K 線，commit 5ea19aa）。
- 後端 `/api/hardware` 分桶彙整、GPU `util` 回 `{avg,min,max}`；前端粒度可切（30分/時/天/週/月）。**採集低頻、不增負擔**是驗收硬條件。

### 4.5 其他慣例
- 所有顏色/圓角**走 CSS 變數**，不要寫死 hex。
- 數值/ID 加 `.mono`（tabular-nums）。
- focus 可見性：互動元件 `:focus-visible{outline:2px solid var(--green)}`（L103），別移除 outline。
- 圖片 `loading="lazy"`。

---

## 5. 畫面調整工作流程（每次動 UI 照這個跑）

1. **唯讀診斷**：用 `google-chrome --headless --screenshot --window-size=1440,900 http://localhost:3500/`（桌機）與 `--window-size=390,844`（手機）先截現況，定位問題（可比對 server 吐出 HTML vs 磁碟檔，排除 serve 到舊檔）。
2. **呈方案等同意**（plan-before-execute）：問題 + 根因 + 改哪段 CSS/JS（引用真實行號）。
3. **改**：沿用既有 token / 範式（§1、§4）；overlay 元素記得 base `display:none`。
4. **雙寬度截圖驗收**：桌機 1440 + 手機 390 各一張，**兩張都要看**（§6.1）。確認：桌機 244px 側欄 + 主內容雙欄正常；手機收合單欄、漢堡 + 遮罩正常。
5. **若改了狀態色/狀態顯示**：對齊狀態色票語意（§1.2）與 `job_status`。
6. commit（引用 FR/S 編號），dev-log 記任何踩到的雷。

---

## 6. UI 踩雷地圖（含根因 + 避免重演）

### 6.1 `.scrim` 在桌機偷吃一個 grid 格子 → 整頁位移破版（2026-06-18，commit 3b2391f）
- **現象**：桌機寬度下側欄被撐到佔滿、主內容擠出畫面外（像「只剩一條超寬側欄」）。CSS 有正常載入，純排版層問題。
- **根因**：`.app` 是兩欄 grid（`244px 1fr`），但底下有 **3 個子元素** `.scrim`→`.side`→`.main`。`.scrim`（手機選單遮罩）的 `position:fixed` **只寫在 `@media(max-width:860px)` 內**，桌機下它是正常 in-flow `div`，吃掉第 1 格 → `.side` 落到 1fr 寬欄、`.main` 換行掉到第 2 列窄欄。
- **修法**：`.scrim{display:none}` 設為 base style，只在手機 media query 內 `display:block;position:fixed`。
- **避免重演**：
  - **CSS Grid 子元素數要對齊「欄數×可見列數」**：任何放進 grid 但其實是 overlay 的元素（遮罩/彈窗/toast），**base style 預設就要脫離排版流**（`position:fixed/absolute` 或 `display:none`），不要只在某 media query 內才脫流。
  - overlay 類「平常該隱形」的元素：**base 預設 `display:none`，由 media query 或 JS class 主動開啟**，比「預設顯示、靠定位藏起來」更不易誤吃版面。
  - **改 RWD 後桌機+手機都要截圖**，不要只測有改到的那一端。

### 6.2 只測改動那一端 → 另一端破版沒被發現
- 直接後果就是 6.1。**驗收 = 雙寬度截圖**已寫進 §5 流程，視為硬規則。

### 6.3 硬體趨勢圖被實作成 avg 折線（規格要 K 線）
- **根因**：「趨勢圖」沒對齊規格的「類股票 K 線（高低條 + 中線）」。審查抓到後改正（commit 5ea19aa）+ 補後端 `_aggregate` 回 `{avg,min,max}`。
- **避免**：圖表類需求先確認「要哪種圖、要哪些統計量」，前後端契約一起定（前端是 `_aggregate` 唯一消費者）。

### 6.4 輪詢沒在離頁時停 → 背景持續打後端
- **避免**：每個 `setInterval` 都要有對應的 `clearInterval` 在離頁/切頁時觸發（§4.2 已是既有範式，照抄）。

### 6.5 媒體 `<img>/<video>` 沒設 onerror → 檔被 retention 清掉後一片破圖/404
- **避免**：媒體一律假設可能不存在，`onerror` 換容錯文案（§4.3）。

---

## 7. skill 化建議（給轉換的 AI）

- **觸發**：要動 `dashboard/` 任何畫面、CSS、RWD、配色、互動、圖表時載入。
- **核心兩塊**：
  - **規範卡**：§1 Design Token + §2 互動狀態 + §3 RWD（讓 AI 不自創色/字級、知道 toast/skeleton 的取捨）。
  - **操作流程 + 避坑**：§5 畫面調整工作流程（含雙寬度截圖指令）+ §6 踩雷地圖。
- **務必內嵌可執行的截圖驗收指令**（headless chrome 桌機+手機），這是防 6.1 重演的關鍵。
- 指向 spec 設計決策手冊 §3/§7 與 D-027/D-033 為權威，本檔提供實作範式與脈絡。
