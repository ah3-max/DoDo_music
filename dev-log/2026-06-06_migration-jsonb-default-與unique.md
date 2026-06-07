# 2026-06-06 migration 對真實 DB 跑不起來 + ORM/migration 漂移

## 1. 發生什麼錯
在用 throwaway Postgres 16 實跑 `alembic upgrade head` 驗證 Sprint 0 migration 時，建 `video_job` 直接失敗：

```
asyncpg.exceptions.InvalidTextRepresentationError: invalid input syntax for type json
DETAIL:  Token "'" is invalid.
[SQL: CREATE TABLE video_job ( ... gate_state JSONB DEFAULT '''{}''' NOT NULL, ... )]
```

產出的 DDL 是 `DEFAULT '''{}'''`（三層引號）。代表這份 migration **從來沒在真實 Postgres 上成功跑過**（與「專案無 .env、未配置真實 DB」一致）。

再用 `alembic revision --autogenerate` 比對 ORM 與 DB，另發現 2 處不一致：
- `op.drop_table('system_kv')` — `system_kv` 表沒有對應 ORM model。
- `op.create_unique_constraint(None, 'dna_script', ['job_id'])` — ORM 標了 `unique=True`，migration 卻沒建。

## 2. 嘗試了哪些方法與結果
- **本機跑不了**：專案 `.venv` 是 Python 3.14 且無 `pip`/`ensurepip`；系統 python 也無 pytest/alembic。
- 改走 **docker**：throwaway `postgres:16-alpine` + `python:3.11-slim`（裝 alembic/sqlalchemy/asyncpg/greenlet）跑 migration，成功重現錯誤。
- 修 4 個 JSONB 欄位的預設：`server_default="'{}'"`／`"'[]'"` → `server_default=sa.text("'{}'::jsonb")`／`sa.text("'[]'::jsonb")`（gate_state / models / workflow_json / allowed_levels）→ `upgrade` 通過。
- migration 補 `dna_script.job_id` 的 `unique=True`；models.db 補 `SystemKv` model → `autogenerate` 由 2 op 變 **0 op**。
- 重跑 `upgrade → downgrade → re-upgrade` 全綠；型別（uuid vs varchar(16)）、server_default、seed 計數皆正確。

## 3. 根因與如何避免重演
**根因**
- `op.create_table` 內 JSONB/JSON 的 `server_default` 若給「Python 字串」，SQLAlchemy 會把它當字串字面值再加一層引號 → 變成非法 JSON。JSON/JSONB 的 DB 預設必須用 raw SQL 表達式 `sa.text("'...'::jsonb")`；布林同理用 `sa.text("true"/"false")`。
- 手寫 migration 與 ORM 容易漂移（漏 `unique`、有表但沒 model）。

**如何避免重演**
1. **任何 migration 變更，都要對真實 Postgres 跑一次 `upgrade`/`downgrade`，並跑 `alembic revision --autogenerate` 確認為 0 op**（已列入修補文件 P0-1 驗收）。本機請用 Python 3.11 venv 或 docker，**勿用 3.14 裸 venv**（連 pip 都沒有，且 asyncpg/librosa 無 3.14 wheel）。
2. JSONB/JSON 預設一律 `sa.text("...::jsonb")`；布林 `sa.text("true"/"false")`；整數/enum 可用字串字面值（PG 會自動轉型）。
3. 每張實體表都要有對應 ORM model（`system_kv` 已補 `SystemKv`），讓 `autogenerate` 能持續當 ORM↔migration 的一致性守門員。

**相關**：docs/2026-06-06_sprint0-可維護性修補.md（P0-1/P1-3）。
