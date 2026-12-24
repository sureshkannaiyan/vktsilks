from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    app_name: str = "VKT Silks & Sarees API"
    api_prefix: str = "/api/v1"
    database_url: str = ""  # Required: PostgreSQL connection URL from environment
    chatbot_database_url: str = ""  # Dedicated PostgreSQL login with SELECT-only column grants
    redis_url: str = "redis://localhost:6379/0"
    media_root: str = "./private_media"
    public_media_root: str = "./public_media"
    public_media_base_url: str = ""
    tryon_provider: str = "pruna"
    tryon_api_key: str = ""
    tryon_api_base_url: str = "https://api.pruna.ai/v1"
    tryon_model: str = "p-image-try-on"
    tryon_fallback_provider: str = "openai"
    tryon_fallback_enabled: bool = True
    tryon_timeout_seconds: int = 75
    tryon_result_retention_days: int = 7
    openai_api_key: str = ""
    openai_image_model: str = "gpt-image-2.6-sunburst"
    chatbot_enabled: bool = False
    chatbot_model: str = "gpt-6.3-astra"
    chatbot_reasoning_effort: str = "medium"
    chatbot_max_output_tokens: int = 900
    chatbot_rate_limit_per_minute: int = 20
    max_upload_mb: int = 10
    jwt_secret: str = "local-development-only-change-me-32-bytes"
    access_token_minutes: int = 30
    cors_origins: str = ""
    smtp_host: str = "smtpout.secureserver.net"
    smtp_port: int = 465
    smtp_username: str = "contact@vktsilksandsarees.in"
    smtp_password: str = ""
    smtp_from_email: str = "contact@vktsilksandsarees.in"
    smtp_from_name: str = "VKT Silks & Sarees"
    smtp_use_tls: bool = False
    imap_host: str = "imap.secureserver.net"
    imap_port: int = 993
    imap_sent_folder: str = "Sent"
    msg91_enabled: bool = False
    msg91_authkey: str = ""
    msg91_sms_template_id: str = ""
    msg91_sms_url: str = "https://control.msg91.com/api/v5/flow"
    msg91_timeout_seconds: int = 15
    msg91_whatsapp_enabled: bool = False
    msg91_whatsapp_integrated_number: str = ""
    msg91_whatsapp_url: str = "https://control.msg91.com/api/v5/whatsapp/whatsapp-outbound-message/bulk"
    msg91_sms_campaign_template_id: str = ""
    razorpay_enabled: bool = False
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
