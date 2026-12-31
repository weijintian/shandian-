from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = DATA_DIR / "uploads"
OUTPUT_DIR = DATA_DIR / "outputs"

for d in (DATA_DIR, UPLOAD_DIR, OUTPUT_DIR):
    d.mkdir(parents=True, exist_ok=True)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "声浪获客 · 本地生活工作台"
    APP_ENV: str = "development"
    APP_HOST: str = "0.0.0.0"
    APP_PORT: int = 8000

    SECRET_KEY: str
    ACCESS_TOKEN_EXPIRE_HOURS: int = 168

    DATABASE_URL: str = f"sqlite:///{(DATA_DIR / 'ktv_agent.db').as_posix()}"

    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str

    LLM_API_KEY: str = ""
    LLM_BASE_URL: str = "https://api.deepseek.com/v1"
    LLM_MODEL: str = "deepseek-chat"

    KLING_API_KEY: str = ""
    KLING_API_BASE: str = "https://api.klingai.com"

    DOUYIN_COLLECTOR_URL: str = ""
    DOUYIN_COLLECTOR_TOKEN: str = ""
    XHS_WEBHOOK_TOKEN: str = ""
    DOUYIN_WEBHOOK_TOKEN: str


settings = Settings()
