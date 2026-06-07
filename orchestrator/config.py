from pydantic_settings import BaseSettings
from typing import List


class Settings(BaseSettings):
    database_url: str
    port: int = 3500
    comfy_endpoints: str = ""
    lmstudio_endpoint: str = "http://192.168.1.216:1234"
    storage_root: str = "./storage"
    n8n_webhook_url: str = ""
    telegram_bot_token: str = ""
    timezone: str = "Asia/Taipei"   # 排程/時段窗的本地時區（D-012）

    @property
    def comfy_endpoint_list(self) -> List[str]:
        return [e.strip() for e in self.comfy_endpoints.split(",") if e.strip()]

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = Settings()
