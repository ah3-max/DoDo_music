# 2026-06-06 migration 0002：新增 awaiting 至 job_status enum

## 1. 背景
F2 修補（gate 三缺陷）需要 `job_status` 新增 `awaiting` 值，讓 gate hold 狀態語意清晰、不與主迴圈撈 queue 衝突。

## 2. 驗證流程（throwaway postgres:16-alpine）

```
docker run -d --name bgm_test_pg --rm -e POSTGRES_PASSWORD=testpw -e POSTGRES_DB=bgmtest -p 15432:5432 postgres:16-alpine
DATABASE_URL=postgresql+asyncpg://postgres:testpw@localhost:15432/bgmtest alembic upgrade head
  → 0001 OK，0002 OK（ALTER TYPE job_status ADD VALUE IF NOT EXISTS 'awaiting'）
```

**enum 確認**：8 值（render/ready/paused/sched/queue/error/archived/awaiting）✓

**downgrade -1**（0002→0001，設計為 no-op）：
- PG 無法移除 enum 值，downgrade 函式是空的 → 正常執行不報錯 ✓
- downgrade 後 `awaiting` 仍在 enum（預期行為）✓

**re-upgrade**（0001→0002）：
- `ADD VALUE IF NOT EXISTS` 冪等，第二次跑不炸 ✓

**autogenerate probe**：upgrade/downgrade 皆 `pass`（0 op）✓ → ORM 與 DB schema 一致。

## 3. 警告：video_job / dna_script 互有 FK 導致 sort cycle

```
SAWarning: Cannot correctly sort tables; there are unresolvable cycles between
tables "dna_script, video_job"...
```

**根因**：`video_job.dna_script_id` FK→ `dna_script`，且 `dna_script.job_id` FK→ `video_job`，兩表互指。Alembic 的 dependency sort 無法決定建表順序（雖然 0001 的 `create_table` 已手動排好，執行無誤）。

**影響**：autogenerate 會出現此警告，但實際 schema ops 仍正確。部署時 `upgrade` 不受影響，因為 0001 已把 FK 用 deferrable/add constraint 的方式寫好順序。

**日後處理**：
- 根本修法是移除 `video_job.dna_script_id` 欄（冗餘的 forward FK，目前沒有產品程式碼使用）+ 建對應 drop-column migration。此工作排到後續 Story，不阻塞本批。
- ORM 層已改用 `DnaScript.job_id` 作為兩側 relationship 的 join 條件（見 `models/db.py`），消除 SQLAlchemy mapper 方向歧義，mapper 測試已通過。

## 4. 相關
- F2 修補方案：`docs/2026-06-06_sprint1-S010-012-可維護性修補方案.md`
- ORM 修改：`orchestrator/models/db.py`（VideoJob.dna_script / DnaScript.job 兩側加 primaryjoin + foreign_keys）
