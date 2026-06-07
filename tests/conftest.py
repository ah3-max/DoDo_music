"""
測試環境共用設置。
注入 DATABASE_URL 讓 Settings() 可在不連線 DB 的單元測試中 import 成功。
"""
import os

# 單元測試不需真實 DB；設 dummy URL 讓 pydantic-settings 通過 required 驗證
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost/test")
