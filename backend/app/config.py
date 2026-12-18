from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    app_env: str = "development"
    app_name: str = "VKT Silks & Sarees API"
    api_prefix: str = "/api/v1"
    database_url: str = "sqlite:///./vkt_dev.db"
    redis_url: str = "redis://localhost:6379/0"
    media_root: str = "./private_media"
    public_media_root: str = "./public_media"
    public_media_base_url: str = ""
    tryon_provider: str = ""
    tryon_api_key: str = ""
    tryon_api_base_url: str = ""
    max_upload_mb: int = 10
    jwt_secret: str = "local-development-only-change-me-32-bytes"
    access_token_minutes: int = 30
    cors_origins: str = ""
    razorpay_enabled: bool = False
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

settings = Settings()
