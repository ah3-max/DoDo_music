# 2026-06-19 多 session 平行共享同一 working tree 的坑（S-035 比測台引擎收尾時）

> 本次不是程式邏輯 bug，而是**多 session 平行開發共用同一個 git working directory** 引發的協調坑。
> S-035 本身乾淨 commit（`5f4ee66`，全測 144 passed、migration 0006 可逆），但過程踩到數個雷，記錄避免重演。

## 1. 發生什麼錯

我在做 **S-035（比測台後端引擎）**，另一 session 同時在做 **S-026（Dashboard 硬體 K 線）**，兩者**共享同一個 working directory + git repo**（非各自 worktree/clone）。期間連續踩到：

- **(a) `db.py` 第一次 Edit 失敗**：`File content has changed since it was last read`。我讀取後、編輯前，並行 session 把 `HardwareSample` 寫進了 `db.py`。
- **(b) migration revision 撞號**：我原計畫用 `0005`，但並行 session 已建 `migrations/versions/0005_hardware_sample.py`。
- **(c) git 狀態在 session 內劇烈飄移**：起始 gitStatus 快照是「spec 為 `M`、hardware/db/scheduler 乾淨」；中途即時 `git status` 卻是「db/scheduler/hardware 變 `M`、`0005` 為 `??`」；之後又收回乾淨——而 `HEAD` 始終是 `933e2d4`、**無新 commit**。研判並行 session 在反覆 `reset`/`recommit` 編輯 `933e2d4`。
- **(d) `bench.py` 在 session 開始時就已 untracked 存在**：起始 gitStatus 有 `?? orchestrator/services/bench.py`，我規劃時沒留意，`Write` 時重建了它（工具回報 `created`，表示寫入當下不存在——疑似已被並行 session 清掉）。

## 2. 嘗試了哪些方法與結果

- **(a)** 重讀 `db.py` → 看到 `HardwareSample` 在檔末 → 改用 **append 到檔末**（不碰別軌區塊，textual 衝突面最小）。成功。
- **(b)** 改用 **`0006`**（`down_revision="0005"`）。`alembic upgrade head` 從 `0001`→`0006` 跑通、`downgrade -1`/`upgrade head` 可逆驗過。
- **(c)** 不再信任任何舊快照，用一次**權威即時偵察**（`git log` / `git show --stat HEAD` / `git ls-files migrations/`）確認 `HEAD=933e2d4` 已含 S-026 全部、`0005` 已 committed。釐清後才動手。
- **commit 協調**：先問使用者，定「S-026 先 commit、我隨後」；但偵察發現 **S-026 早已 committed（`933e2d4`，本 session 開始前就在）**，代 commit 不需要 → 直接收尾。
- **commit 防掃**：`git add` 精準列出**自軌 6 檔** + 「staged 數必須正好 6，否則 `exit 1` 中止」守衛 + `git diff --cached --name-only` 複查。結果 `5f4ee66` 只含 S-035 的 6 檔，未掃進別軌 `dashboard`/`docs/README.md` 與所有 untracked docs。

## 3. 根因

CLAUDE.md §開發紀律允許「多 session 平行」，但這裡是**多 session 共用同一個 working directory + 同一個 git index/HEAD**，不是各自獨立 worktree/clone。後果：

- 兩軌的未 commit 變更、index、HEAD 互相可見且互相影響；共改熱點檔（`db.py`、`dashboard`）會撞、migration 序號會搶。
- **session 起始的 gitStatus 是「快照」**（系統明示「will not update during the conversation」），與即時狀態可能嚴重不符——拿它當真就會誤判。
- 並行 session 對共享 repo 做非平凡 git 操作（疑似 `reset --soft` + 重新 commit），使 working tree 狀態在我工作期間反覆變動。
- `bench.py` 被重建：起手沒檢視 gitStatus 的 `??` 清單，新建檔前未確認該路徑是否已有 untracked 檔（untracked 檔被覆蓋，**git 無歷史可救回**）。

## 4. 這次的處置（已生效）

`0006` 避撞號、`db.py` append 檔末、commit staged 守衛 + 精準 add、與使用者確認協調。S-035 乾淨落地、未污染別軌。

## 5. 如何避免重演

**流程面（建議使用者採用）**
- **多 session 平行請各自用 `git worktree`（獨立工作目錄、共享 repo）或獨立 clone**，不要共用同一個 working directory。否則共改檔與 git 操作會持續互相踩踏，本次的坑會反覆出現。
- 若仍共用 working tree：**同一時間只讓一軌做 git 寫操作（add/commit/reset）**，序列化提交；共享 working tree 上**絕不 `git checkout -b`**（會連帶切換別軌的工作目錄）。本專案慣例直接在 `main` 推進。

**操作面（我方紀律）**
- **不信任 session 起始 gitStatus 快照**：開工前、commit 前都即時 `git status` / `git diff --stat` 重查。
- **新建檔前先查 `??` 清單**：確認該路徑沒有既存 untracked 檔，避免覆蓋未追蹤的前序/他軌工作。
- **migration 序號先查現有最大號**（含 untracked 與已 committed）：`ls migrations/versions/` + `git ls-files migrations/versions/`，取 max+1。
- **commit 一律精準 `git add <明確路徑>` + 檔數守衛 + `git diff --cached --name-only` 複查**；**絕不 `git add -A` / `git add .`**（會把別軌 WIP 與 untracked 文件掃進來）。
- 共改熱點檔（如 `db.py`）各軌新增**盡量 append 到檔末、用清楚註解區塊隔開**；介面契約（ORM 欄位/API shape）凍結後各軌以 stub 推進（CLAUDE.md §開發紀律既有原則）。
- **誤連 DB 防護**：跑 `alembic` 一律顯式 `DATABASE_URL=<throwaway>` 指定，且先確認 `migrations/env.py` 的 url 來源（本專案優先讀 `DATABASE_URL` env，`alembic.ini` 只有假 placeholder，故設了 env 才安全）——驗 migration 用 throwaway PG，不對正式庫跑。
